"""YouTube account connection, OAuth and analytics routes.

Split out of dashboard.py. Names that live in another web module are
referenced as ``_<module>.name`` (looked up at call time), so shared state
such as ``_core._running`` stays a single value across modules.
"""
import asyncio
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from config import OUTPUT_DIR, YOUTUBE_CLIENT_SECRETS, YOUTUBE_TOKEN_FILE
from jsonio import atomic_write_text as _atomic_write_text
import agent_memory as _agent
import goals as _goals

from web import core as _core
from web import growth as _growth
from web.core import logger, BASE

router = APIRouter()


@router.get("/api/status")
async def get_status() -> JSONResponse:
    stype = _core._secrets_type()
    token_ok = YOUTUBE_TOKEN_FILE.exists()
    secrets_ok = stype == "installed"
    return JSONResponse({
        "running":       _core._running,
        "videos":        _core._scan_videos(),
        "token_ok":      token_ok,
        "secrets_ok":    secrets_ok,
        "secrets_type":  stype,
    })


@router.get("/api/youtube/channel")
async def get_channel() -> JSONResponse:
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"connected": False, "reason": "no_token"})
    try:
        info = await asyncio.to_thread(_core._fetch_channel_info)
        return JSONResponse({"connected": True, **info})
    except Exception as e:
        return JSONResponse({"connected": False, "reason": str(e)})


@router.post("/api/youtube/reauth")
async def youtube_reauth() -> JSONResponse:
    """Delete token.json and re-run full OAuth to pick up new scopes."""
    if YOUTUBE_TOKEN_FILE.exists():
        YOUTUBE_TOKEN_FILE.unlink()
        _core.logger.info("token.json deleted — re-auth required")
    return await youtube_connect()


@router.post("/api/youtube/connect")
async def youtube_connect() -> JSONResponse:
    if not YOUTUBE_CLIENT_SECRETS.exists():
        return JSONResponse({"error": "client_secrets.json not found"}, status_code=400)
    if _core._oauth_running:
        return JSONResponse({"error": "OAuth already in progress"}, status_code=409)
    _core._oauth_running = True
    asyncio.create_task(_oauth_task())
    return JSONResponse({"status": "started"})


async def _oauth_task() -> None:
    try:
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": "Opening browser for YouTube OAuth consent..."})
        await asyncio.to_thread(_run_blocking_oauth)
        info = await asyncio.to_thread(_core._fetch_channel_info)
        await _core._broadcast({
            "type":     "youtube_connected",
            "success":  True,
            "token_ok": True,
            "channel":  info,
        })
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"YouTube connected: {info.get('title', 'channel')}"})
    except Exception as exc:
        await _core._broadcast({"type": "youtube_connected", "success": False, "error": str(exc)})
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"YouTube OAuth failed: {exc}"})
    finally:
        _core._oauth_running = False


def _run_blocking_oauth() -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow
    from upload import SCOPES
    flow = InstalledAppFlow.from_client_secrets_file(str(YOUTUBE_CLIENT_SECRETS), SCOPES)
    creds = flow.run_local_server(port=0)
    YOUTUBE_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")


@router.get("/api/youtube/analytics")
async def get_youtube_analytics() -> JSONResponse:
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"connected": False, "reason": "no_token"})
    try:
        data = await asyncio.to_thread(_fetch_full_analytics)
        _core._cached_analytics = {"connected": True, **data}
        asyncio.create_task(_growth._agent_learn_task())
        asyncio.create_task(asyncio.to_thread(_growth._run_goal_check))
        return JSONResponse(_core._cached_analytics)
    except Exception as exc:
        return JSONResponse({"connected": False, "reason": str(exc)})


@router.post("/api/sync-all")
async def sync_all() -> JSONResponse:
    """
    Full sync in one shot:
      1. Fetch YouTube Analytics (OAuth) → populate _cached_analytics
      2. Run goal check with real stats (watch hours, subs, views)
      3. Run agent learn (YouTube Data API) → sync per-video stats
    Returns combined result so the dashboard can update everything at once.
    """
    result: dict = {
        "analytics_ok":     False,
        "goals_updated":    0,
        "goals_completed":  0,
        "videos_learned":   0,
        "errors":           [],
    }

    await _core._broadcast({"type": "log", "level": "INFO",
                      "text": "🔄 Sync All: fetching real YouTube data…"})

    # ── 1. YouTube Analytics ─────────────────────────────────────────────────
    if YOUTUBE_TOKEN_FILE.exists():
        try:
            data = await asyncio.to_thread(_fetch_full_analytics)
            _core._cached_analytics = {"connected": True, **data}
            result["analytics_ok"] = True
            await _core._broadcast({"type": "log", "level": "INFO",
                              "text": "✅ Analytics: fetched channel + video stats"})
        except Exception as exc:
            result["errors"].append(f"analytics: {exc}")
            await _core._broadcast({"type": "log", "level": "WARN",
                              "text": f"⚠ Analytics failed: {exc}"})
    else:
        result["errors"].append("analytics: no YouTube token")

    # ── 2. Goal check with real stats ────────────────────────────────────────
    try:
        newly = await asyncio.to_thread(_growth._run_goal_check)
        gs    = _goals.get_summary()
        result["goals_updated"]   = gs["total"]
        result["goals_completed"] = len(newly)
        await _core._broadcast({"type": "goals_update", "goals": gs})
        if newly:
            await _core._broadcast({"type": "log", "level": "INFO",
                              "text": f"🎯 {len(newly)} goal(s) completed!"})
    except Exception as exc:
        result["errors"].append(f"goals: {exc}")

    # ── 3. Agent learn from YouTube Data API ─────────────────────────────────
    try:
        from config import YOUTUBE_API_KEY as _yk
        if _yk:
            from googleapiclient.discovery import build
            vids     = _core._scan_videos()
            uploaded = [(v["slug"], v["video_id"]) for v in vids if v.get("video_id")]
            if uploaded:
                yt     = build("youtube", "v3", developerKey=_yk)
                id_map = {vid_id: slug for slug, vid_id in uploaded}
                records: list = []
                for i in range(0, len(id_map), 50):
                    batch     = list(id_map.keys())[i:i+50]
                    resp      = await asyncio.to_thread(
                        lambda b=batch: yt.videos().list(
                            part="statistics,snippet,contentDetails", id=",".join(b)
                        ).execute()
                    )
                    for item in resp.get("items", []):
                        vid_id = item["id"]
                        slug   = id_map.get(vid_id, "")
                        s      = item.get("statistics", {})
                        pub    = item["snippet"].get("publishedAt", "")[:10]
                        dur    = _parse_iso_duration(
                            item.get("contentDetails", {}).get("duration", ""))
                        sw     = 0
                        sp     = OUTPUT_DIR / slug / "script.txt"
                        if sp.exists():
                            try:
                                sw = len(sp.read_text(encoding="utf-8").split())
                            except Exception:
                                pass
                        records.append({
                            "slug": slug,
                            "keyword": slug.replace("_", " "),
                            "views":     int(s.get("viewCount", 0)),
                            "likes":     int(s.get("likeCount", 0)),
                            "comments":  int(s.get("commentCount", 0)),
                            "duration_s": dur,
                            "upload_date": pub,
                            "script_words": sw,
                        })
                count = await asyncio.to_thread(_agent.record_batch, records)
                result["videos_learned"] = count

                # Update agent settings last_learn_at
                import datetime as _dt
                cfg = _growth._agent_settings_load()
                cfg["last_learn_at"] = _dt.datetime.utcnow().isoformat()
                cfg["next_learn_at"] = (
                    _dt.datetime.utcnow() +
                    _dt.timedelta(hours=cfg.get("interval_hours", 6))
                ).isoformat()
                cfg["last_learn_count"] = count
                _growth._agent_settings_save(cfg)

                ins  = _agent.get_insights()
                recs = _agent.get_recommendations()
                await _core._broadcast({"type": "agent_updated",
                                  "insights": ins, "recommendations": recs,
                                  "memory_size": len(_agent.get_all().get("videos", {}))})
                await _core._broadcast({
                    "type": "agent_status",
                    "last_learn_at":  cfg["last_learn_at"],
                    "next_learn_at":  cfg["next_learn_at"],
                    "interval_hours": cfg.get("interval_hours", 6),
                    "auto_learn":     cfg.get("auto_learn", True),
                })
                await _core._broadcast({"type": "log", "level": "INFO",
                                  "text": f"🤖 Agent: learned from {count} real YouTube videos"})
    except Exception as exc:
        result["errors"].append(f"agent_learn: {exc}")
        await _core._broadcast({"type": "log", "level": "WARN",
                          "text": f"⚠ Agent learn: {exc}"})

    result["goals"]  = _goals.get_summary()
    result["agent"]  = {
        "insights":        _agent.get_insights(),
        "top_topics":      _agent.get_top_topics(10),
        "recommendations": _agent.get_recommendations(5),
        "memory_size":     len(_agent.get_all().get("videos", {})),
        **_growth._agent_settings_load(),
    }

    await _core._broadcast({"type": "log", "level": "INFO",
                      "text": f"✅ Sync complete — {result['videos_learned']} videos, "
                              f"{result['goals_completed']} goals completed"})
    return JSONResponse(result)


def _fetch_full_analytics() -> dict:
    import logging as _log
    from datetime import date, timedelta
    from upload import get_youtube_service, SCOPES
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    yt = get_youtube_service()
    ch_resp = yt.channels().list(part="snippet,statistics", mine=True).execute()
    if not ch_resp.get("items"):
        return {"channel": None, "videos": [], "channel_analytics": {}}
    ch = ch_resp["items"][0]
    snippet = ch["snippet"]
    stats = ch.get("statistics", {})
    channel_data = {
        "id":          ch["id"],
        "title":       snippet.get("title", ""),
        "thumbnail":   (snippet.get("thumbnails", {}).get("high", {}).get("url")
                        or snippet.get("thumbnails", {}).get("default", {}).get("url")),
        "total_views": int(stats.get("viewCount", 0)),
        "subscribers": int(stats.get("subscriberCount", 0)),
        "video_count": int(stats.get("videoCount", 0)),
        "hidden_subs": bool(stats.get("hiddenSubscriberCount", False)),
    }

    # YouTube Analytics API — watch time, CTR, views (last 28 days)
    # NOTE: "impressions" / "impressionClickThroughRate" are NOT queryable via
    # this API at all, for any channel — verified live against the real API,
    # which returns a hard 400 ("Unknown identifier (impressions) given in
    # field parameters.metrics"), not a permissions error. This isn't a YPP/
    # monetization gate as previously assumed; YouTube simply doesn't expose
    # these metrics outside the Studio UI. See youtube_analytics.py's module
    # docstring for the full story. Not attempting that call anymore — it
    # always failed, it just failed silently.
    channel_analytics: dict = {}
    try:
        creds = Credentials.from_authorized_user_file(str(YOUTUBE_TOKEN_FILE), SCOPES)
        ya = build("youtubeAnalytics", "v2", credentials=creds)
        end_date   = date.today()
        start_date = end_date - timedelta(days=28)

        ya_resp = ya.reports().query(
            ids="channel==MINE",
            startDate=start_date.isoformat(),
            endDate=end_date.isoformat(),
            metrics="views,estimatedMinutesWatched,averageViewDuration,subscribersGained",
        ).execute()
        if ya_resp.get("rows"):
            headers = [h["name"] for h in ya_resp["columnHeaders"]]
            channel_analytics = dict(zip(headers, ya_resp["rows"][0]))

    except Exception as exc:
        _log.getLogger(__name__).warning(f"YouTube Analytics API: {exc}")

    # Monetization progress tracker
    total_views = channel_data["total_views"]
    subscribers = channel_data["subscribers"]

    # YouTube Partner Program thresholds
    monetization = {
        "subscribers_goal": 1000,
        "subscribers_current": subscribers,
        "subscribers_pct": min(100, round(subscribers / 1000 * 100, 1)),
        "watch_hours_goal": 4000,
        "watch_hours_current": round(channel_analytics.get("estimatedMinutesWatched", 0) / 60, 1),
        "watch_hours_pct": min(100, round(
            (channel_analytics.get("estimatedMinutesWatched", 0) / 60) / 4000 * 100, 2
        )),
        "eligible": subscribers >= 1000,  # simplified check
    }

    video_stats: list[dict] = []
    for d in sorted(OUTPUT_DIR.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        uploaded_file = d / "uploaded.txt"
        if not uploaded_file.exists():
            continue
        video_id = uploaded_file.read_text(encoding="utf-8").strip()
        if not video_id:
            continue
        try:
            v_resp = yt.videos().list(part="statistics,snippet", id=video_id).execute()
            if v_resp.get("items"):
                v = v_resp["items"][0]
                vstats = v.get("statistics", {})
                video_stats.append({
                    "id":        video_id,
                    "slug":      d.name,
                    "title":     v["snippet"]["title"],
                    "published": v["snippet"].get("publishedAt", ""),
                    "thumbnail": v["snippet"].get("thumbnails", {}).get("medium", {}).get("url"),
                    "views":     int(vstats.get("viewCount", 0)),
                    "likes":     int(vstats.get("likeCount", 0)),
                    "comments":  int(vstats.get("commentCount", 0)),
                    "drive_id":  (d / "drive_id.txt").read_text(encoding="utf-8").strip()
                                  if (d / "drive_id.txt").exists() else None,
                })
        except Exception:
            pass
    # Normalised summary used by dashboard + Telegram bot
    watch_hours = round(channel_analytics.get("estimatedMinutesWatched", 0) / 60, 1)
    ctr_raw     = channel_analytics.get("impressionClickThroughRate", 0) or 0
    avg_dur_s   = int(channel_analytics.get("averageViewDuration", 0) or 0)
    avg_dur_str = f"{avg_dur_s // 60}m {avg_dur_s % 60}s" if avg_dur_s else "—"

    summary = {
        "total_views":       channel_analytics.get("views", 0) or channel_data["total_views"],
        "watch_hours":       watch_hours,
        "subscribers":       channel_data["subscribers"],
        "estimated_revenue": round(channel_analytics.get("estimatedRevenue", 0.0) or 0.0, 2),
        "ctr":               round(ctr_raw * 100, 1),
        "avg_view_duration": avg_dur_str,
    }
    ypp = {
        "eligible":         channel_data["subscribers"] >= 1000 and watch_hours >= 4000,
        "watch_hours":      watch_hours,
        "watch_hours_pct":  min(100.0, round(watch_hours / 4000 * 100, 1)),
        "subscribers":      channel_data["subscribers"],
        "subscribers_pct":  min(100.0, round(channel_data["subscribers"] / 1000 * 100, 1)),
    }

    # Add per-video fields the frontend expects
    for v in video_stats:
        slug = v.get("slug", "")
        v["keyword"]       = slug.replace("_", " ")
        v["drive_backed_up"] = (OUTPUT_DIR / slug / "drive_id.txt").exists() if slug else False
        v["watch_minutes"] = None   # per-video watch data requires Analytics API per-video query
        v["ctr"]           = None
        v["estimated_revenue"] = None
        v["short_url"]     = (f"https://youtube.com/shorts/{(OUTPUT_DIR / slug / 'short' / 'uploaded.txt').read_text().strip()}"
                               if slug and (OUTPUT_DIR / slug / "short" / "uploaded.txt").exists() else None)

    return {
        "channel":          channel_data,
        "videos":           video_stats,
        "channel_analytics": channel_analytics,
        "monetization":     monetization,
        "summary":          summary,
        "ypp":              ypp,
    }


@router.get("/api/analytics/per-video")
async def get_per_video_analytics() -> JSONResponse:
    """
    Fetch view/like/comment counts for all uploaded videos using
    YouTube Data API v3 (no Analytics API needed — just YOUTUBE_API_KEY).
    """
    vids = _core._scan_videos()
    uploaded = [(v["slug"], v["video_id"]) for v in vids if v.get("video_id")]
    if not uploaded:
        return JSONResponse({"videos": []})

    from config import YOUTUBE_API_KEY
    if not YOUTUBE_API_KEY:
        return JSONResponse({"videos": [], "error": "YOUTUBE_API_KEY not set"})

    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        id_to_slug = {vid_id: slug for slug, vid_id in uploaded}
        all_video_ids = list(id_to_slug.keys())
        result = []
        for i in range(0, len(all_video_ids), 50):
            batch = all_video_ids[i:i + 50]
            resp  = yt.videos().list(
                part="statistics,snippet,contentDetails", id=",".join(batch)
            ).execute()
            for item in resp.get("items", []):
                vid_id = item["id"]
                slug   = id_to_slug.get(vid_id, "")
                s      = item.get("statistics", {})
                dur    = item.get("contentDetails", {}).get("duration", "")
                # Parse ISO 8601 duration to seconds
                dur_s  = _parse_iso_duration(dur)
                # Count replied comments
                replies = 0
                rf = OUTPUT_DIR / slug / "replied_comments.json"
                if rf.exists():
                    try:
                        replies = len(json.loads(rf.read_text(encoding="utf-8")))
                    except Exception:
                        pass
                result.append({
                    "slug":          slug,
                    "video_id":      vid_id,
                    "title":         item["snippet"].get("title", ""),
                    "published_at":  item["snippet"].get("publishedAt", ""),
                    "thumbnail":     (item["snippet"].get("thumbnails", {})
                                      .get("medium", {}).get("url")),
                    "views":         int(s.get("viewCount", 0)),
                    "likes":         int(s.get("likeCount", 0)),
                    "comments":      int(s.get("commentCount", 0)),
                    "duration_s":    dur_s,
                    "has_short":     (OUTPUT_DIR / slug / "short" / "video.mp4").exists(),
                    "short_id":      ((OUTPUT_DIR / slug / "short" / "uploaded.txt")
                                       .read_text(encoding="utf-8").strip()
                                       if (OUTPUT_DIR / slug / "short" / "uploaded.txt").exists()
                                       else None),
                    "drive_backed_up": (OUTPUT_DIR / slug / "drive_id.txt").exists(),
                    "replies":       replies,
                })
        result.sort(key=lambda x: x.get("views", 0), reverse=True)
        return JSONResponse({"videos": result})
    except Exception as exc:
        _core.logger.warning(f"per-video analytics failed: {exc}")
        return JSONResponse({"videos": [], "error": str(exc)})


def _parse_iso_duration(dur: str) -> int:
    """Convert ISO 8601 duration (PT4M13S) to total seconds."""
    import re as _re
    m = _re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur)
    if not m:
        return 0
    h, mn, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mn * 60 + s


@router.get("/api/youtube/quota")
async def youtube_quota() -> JSONResponse:
    """Rough Data API units used today (Pacific day) and whether the quota is exhausted."""
    import yt_quota
    return JSONResponse(yt_quota.summary())


@router.get("/api/analytics/export.csv")
async def export_analytics_csv():
    from fastapi.responses import StreamingResponse
    import io, csv as _csv
    vids = _core._scan_videos()
    out  = io.StringIO()
    w    = _csv.writer(out)
    w.writerow(["Slug", "Keyword", "Upload Date", "Video ID", "YT Link",
                "Has Short", "Short ID", "Short Link", "Drive Backed Up",
                "Stages Done"])
    for v in vids:
        stages_done = sum(1 for s in (v.get("stages") or {}).values() if s)
        vid_id  = v.get("video_id") or ""
        short_id = v.get("short_video_id") or ""
        w.writerow([
            v.get("slug", ""),
            v.get("keyword", ""),
            v.get("upload_date") or "",
            vid_id,
            f"https://youtube.com/watch?v={vid_id}" if vid_id else "",
            "Yes" if v.get("has_short") else "No",
            short_id,
            f"https://youtube.com/shorts/{short_id}" if short_id else "",
            "Yes" if v.get("drive_backed_up") else "No",
            stages_done,
        ])
    out.seek(0)
    return StreamingResponse(
        iter([out.read()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=ytauto_videos.csv"},
    )
