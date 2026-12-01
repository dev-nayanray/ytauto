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
    from upload import secrets_ready
    stype = _core._secrets_type()
    token_ok = YOUTUBE_TOKEN_FILE.exists()
    try:
        from jsonio import read_json
        from meditation import settings as _ms
        med_ok = _ms.load().token_path.exists()
        import channels as _ch
        med_channel = _ch.channel_title("meditation")
    except Exception:
        med_ok, med_channel = False, None
    return JSONResponse({
        "running":       _core._running,
        "videos":        _core._scan_videos(),
        "token_ok":      token_ok,
        "secrets_ok":    secrets_ready(),
        "secrets_type":  stype,
        "meditation_connected": med_ok,
        "meditation_channel":   med_channel if med_ok else None,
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
    from upload import oauth_client_info
    if not YOUTUBE_CLIENT_SECRETS.exists():
        return JSONResponse({"error": "client_secrets.json not found"}, status_code=400)
    info = oauth_client_info()
    if not info["ok"]:
        return JSONResponse({"error": info["message"]}, status_code=400)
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
    # Full-access login (uploads + Analytics + Drive) for the main pipeline; the channel picked on
    # Google's screen is registered under its own id and assigned to the main pipeline (token.json).
    import channels
    channels.connect_new(role="main", full=True)


def _resolve_channel(channel: str | None) -> tuple[str, bool]:
    """(channel key for channels.*, is_main_pipeline_channel). Empty/"main" = the main pipeline's channel."""
    import channels
    key = (channel or "main").strip()
    main_id = channels.resolve("main")
    is_main = key == "main" or (main_id is not None and key == main_id)
    return ("main" if is_main else key), is_main


@router.get("/api/youtube/analytics")
async def get_youtube_analytics(channel: str = "main") -> JSONResponse:
    import channels
    key, is_main = _resolve_channel(channel)
    if not channels.is_connected(key):
        return JSONResponse({"connected": False, "reason": "This channel is not connected — Account page → YouTube channels"})
    try:
        data = await asyncio.to_thread(_fetch_full_analytics, key)
        result = {"connected": True, "channel_key": channel or "main", **data}
        if is_main:
            _core._cached_analytics = result
            asyncio.create_task(_growth._agent_learn_task())
            asyncio.create_task(asyncio.to_thread(_growth._run_goal_check))
        return JSONResponse(result)
    except Exception as exc:
        msg = str(exc)
        if "invalid_grant" in msg:
            msg = "The channel's login expired — reconnect it on the Account page."
        return JSONResponse({"connected": False, "reason": msg})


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


def _local_video_map(key: str) -> dict:
    """{YouTube video id: local folder} for videos this app made for the channel's pipeline(s)."""
    import channels
    cid = channels.resolve(key) or key
    roles = ["main"] if key == "main" else channels.roles_of(cid)
    roots = []
    if "main" in roles:
        roots.append(OUTPUT_DIR)
    if "meditation" in roles:
        from meditation import settings as _ms
        roots.append(_ms.load().out_root)
    out = {}
    for root in roots:
        if not root.exists():
            continue
        for d in root.iterdir():
            f = d / "uploaded.txt"
            if d.is_dir() and f.exists():
                vid = f.read_text(encoding="utf-8").strip()
                if vid:
                    out[vid] = d
    return out


def _quick_seo(title: str, description: str, tags: list) -> dict:
    """A fast metadata check for any video (no AI): score 0-100 + what to fix."""
    issues, score = [], 100
    tl = len(title or "")
    if tl < 30:
        issues.append("Title is short — aim for 40-70 characters with the main search phrase first"); score -= 15
    elif tl > 90:
        issues.append("Title is very long — YouTube cuts it after ~70 characters in search"); score -= 8
    dl = len(description or "")
    if dl < 200:
        issues.append("Description is thin — write 200+ characters; the first 2 lines show in search"); score -= 20
    if not tags:
        issues.append("No tags"); score -= 15
    elif len(tags) < 5:
        issues.append(f"Only {len(tags)} tags — add 8-15 relevant search phrases"); score -= 8
    if "#" not in (description or ""):
        issues.append("No hashtags in the description (add 2-3)"); score -= 7
    import re as _re
    if dl > 0 and not _re.search(r"(?m)^\s*0?0:00\b", description or ""):
        issues.append("No chapters (0:00 …) — chapters help long videos rank"); score -= 5
    return {"score": max(0, score), "issues": issues}


def _channel_uploads(yt, limit: int = 50) -> list[dict]:
    """The channel's latest uploads with stats (2 quota units per 50 videos)."""
    ch = yt.channels().list(part="contentDetails", mine=True).execute().get("items") or []
    if not ch:
        return []
    uploads = ch[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    ids: list[str] = []
    token = None
    while len(ids) < limit:
        resp = yt.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=50,
                                       pageToken=token).execute()
        ids += [x["contentDetails"]["videoId"] for x in resp.get("items", [])]
        token = resp.get("nextPageToken")
        if not token:
            break
    out = []
    for i in range(0, len(ids[:limit]), 50):
        resp = yt.videos().list(part="snippet,statistics,contentDetails,status", id=",".join(ids[i:i + 50])).execute()
        for v in resp.get("items", []):
            sn, st = v.get("snippet", {}), v.get("statistics", {})
            dur = _parse_iso_duration(v.get("contentDetails", {}).get("duration", ""))
            out.append({
                "id": v["id"], "title": sn.get("title", ""), "published": sn.get("publishedAt", ""),
                "thumbnail": sn.get("thumbnails", {}).get("medium", {}).get("url"),
                "views": int(st.get("viewCount", 0) or 0), "likes": int(st.get("likeCount", 0) or 0),
                "comments": int(st.get("commentCount", 0) or 0), "duration_s": dur,
                "is_short": 0 < dur <= 180 and ("#short" in (sn.get("title", "") + sn.get("description", "")).lower()
                                                or dur <= 60),
                "privacy": v.get("status", {}).get("privacyStatus"),
                "publish_at": v.get("status", {}).get("publishAt"),
                "seo": _quick_seo(sn.get("title", ""), sn.get("description", ""), sn.get("tags") or []),
            })
    out.sort(key=lambda x: x["published"], reverse=True)
    return out


def _fetch_full_analytics(key: str = "main") -> dict:
    import logging as _log
    from datetime import date, timedelta
    from googleapiclient.discovery import build
    import channels

    yt = channels.youtube(key)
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

    # YouTube Analytics API — watch time, views, avg duration, subs (last 28 days).
    # Needs the yt-analytics scope ("full access" login); YouTube-only logins skip it.
    # ("impressions"/CTR are not queryable through this API for any channel.)
    channel_analytics: dict = {}
    analytics_note = None
    if "https://www.googleapis.com/auth/yt-analytics.readonly" in channels.scopes(key):
        try:
            from upload import load_credentials
            creds = load_credentials(channels.token_path(key))
            ya = build("youtubeAnalytics", "v2", credentials=creds)
            end_date   = date.today()
            start_date = end_date - timedelta(days=28)
            ya_resp = ya.reports().query(
                ids="channel==MINE", startDate=start_date.isoformat(), endDate=end_date.isoformat(),
                metrics="views,estimatedMinutesWatched,averageViewDuration,subscribersGained",
            ).execute()
            if ya_resp.get("rows"):
                headers = [h["name"] for h in ya_resp["columnHeaders"]]
                channel_analytics = dict(zip(headers, ya_resp["rows"][0]))
        except Exception as exc:
            _log.getLogger(__name__).warning(f"YouTube Analytics API: {exc}")
            analytics_note = f"YouTube Analytics unavailable: {str(exc)[:160]}"
    else:
        analytics_note = ("Watch time and 28-day stats need a full-access login — Account page → "
                          "'＋ Connect with full access' and pick this channel.")

    subscribers = channel_data["subscribers"]
    monetization = {
        "subscribers_goal": 1000, "subscribers_current": subscribers,
        "subscribers_pct": min(100, round(subscribers / 1000 * 100, 1)),
        "watch_hours_goal": 4000,
        "watch_hours_current": round(channel_analytics.get("estimatedMinutesWatched", 0) / 60, 1),
        "watch_hours_pct": min(100, round((channel_analytics.get("estimatedMinutesWatched", 0) / 60) / 4000 * 100, 2)),
        "eligible": subscribers >= 1000,
    }

    local = _local_video_map(key)
    video_stats: list[dict] = []
    try:
        for v in _channel_uploads(yt, 50):
            d = local.get(v["id"])
            v["slug"] = d.name if d else ""
            v["made_by_app"] = bool(d)
            video_stats.append(v)
    except Exception as exc:
        _log.getLogger(__name__).warning(f"channel uploads: {exc}")

    watch_hours = round(channel_analytics.get("estimatedMinutesWatched", 0) / 60, 1)
    avg_dur_s   = int(channel_analytics.get("averageViewDuration", 0) or 0)
    avg_dur_str = f"{avg_dur_s // 60}m {avg_dur_s % 60}s" if avg_dur_s else "—"
    summary = {
        "total_views":       channel_analytics.get("views", 0) or channel_data["total_views"],
        "watch_hours":       watch_hours,
        "subscribers":       channel_data["subscribers"],
        "estimated_revenue": round(channel_analytics.get("estimatedRevenue", 0.0) or 0.0, 2),
        "ctr":               0.0,
        "avg_view_duration": avg_dur_str,
    }
    ypp = {
        "eligible":         channel_data["subscribers"] >= 1000 and watch_hours >= 4000,
        "watch_hours":      watch_hours,
        "watch_hours_pct":  min(100.0, round(watch_hours / 4000 * 100, 1)),
        "subscribers":      channel_data["subscribers"],
        "subscribers_pct":  min(100.0, round(channel_data["subscribers"] / 1000 * 100, 1)),
    }
    for v in video_stats:
        slug = v.get("slug", "")
        root = local[v["id"]].parent if v["id"] in local else OUTPUT_DIR
        v["keyword"]         = slug.replace("_", " ") if slug else v["title"]
        v["drive_backed_up"] = bool(slug) and (root / slug / "drive_id.txt").exists()
        v["watch_minutes"]   = None
        v["ctr"]             = None
        v["estimated_revenue"] = None
        su = root / slug / "short" / "uploaded.txt" if slug else None
        v["short_url"] = f"https://youtube.com/shorts/{su.read_text().strip()}" if su and su.exists() else None

    return {
        "channel": channel_data, "videos": video_stats, "channel_analytics": channel_analytics,
        "monetization": monetization, "summary": summary, "ypp": ypp,
        "analytics_available": bool(channel_analytics), "analytics_note": analytics_note,
    }


@router.get("/api/analytics/per-video")
async def get_per_video_analytics(channel: str = "main") -> JSONResponse:
    """Every recent upload of a channel with views/likes/comments, duration and a quick SEO score."""
    import channels
    key, _ = _resolve_channel(channel)
    if not channels.is_connected(key):
        return JSONResponse({"videos": [], "error": "This channel is not connected"})
    try:
        def _load() -> list[dict]:
            yt = channels.youtube(key)
            local = _local_video_map(key)
            rows = []
            for v in _channel_uploads(yt, 100):
                d = local.get(v["id"])
                slug = d.name if d else ""
                replies = 0
                if d and (d / "replied_comments.json").exists():
                    try:
                        replies = len(json.loads((d / "replied_comments.json").read_text(encoding="utf-8")))
                    except Exception:
                        pass
                rows.append({**v, "slug": slug, "video_id": v["id"], "published_at": v["published"],
                             "made_by_app": bool(d),
                             "has_short": bool(d) and (d / "short" / "video.mp4").exists(),
                             "short_id": ((d / "short" / "uploaded.txt").read_text(encoding="utf-8").strip()
                                          if d and (d / "short" / "uploaded.txt").exists() else None),
                             "drive_backed_up": bool(d) and (d / "drive_id.txt").exists(),
                             "replies": replies})
            rows.sort(key=lambda x: x.get("views", 0), reverse=True)
            return rows
        return JSONResponse({"videos": await asyncio.to_thread(_load), "channel": channel})
    except Exception as exc:
        _core.logger.warning(f"per-video analytics failed ({channel}): {exc}")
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
