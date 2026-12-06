"""Milestones, costs, goals, learning agent, competitors, intelligence, audience insights.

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
from web import youtube as _youtube
from web.core import logger, BASE

router = APIRouter()


_MILESTONES   = [100, 500, 1000, 5000, 10000, 50000, 100_000]


_MILESTONE_FILE = BASE / "milestones.json"


async def _milestone_checker_loop() -> None:
    """Check every 4 hours whether any video has crossed a new view milestone."""
    while True:
        try:
            await asyncio.sleep(4 * 3600)
            await asyncio.to_thread(_check_milestones_sync)
            try:
                from upload import post_publish_tasks
                n = await asyncio.to_thread(post_publish_tasks)
                if n:
                    _core.logger.info(f"Post-publish: engagement comment posted on {n} newly public video(s)")
            except Exception as exc:
                _core.logger.debug(f"Post-publish tasks error: {exc}")
        except asyncio.CancelledError:
            break
        except Exception as exc:
            _core.logger.debug(f"Milestone checker error: {exc}")


def _check_milestones_sync() -> None:
    from config import YOUTUBE_API_KEY
    if not YOUTUBE_API_KEY:
        return

    import state_store
    history: dict[str, list[int]] = state_store.load("milestones", {}, legacy=_MILESTONE_FILE)

    vids = _core._scan_videos()
    uploaded = [(v["slug"], v["video_id"]) for v in vids if v.get("video_id")]
    if not uploaded:
        return

    try:
        from googleapiclient.discovery import build
        yt      = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        id_map  = {vid_id: slug for slug, vid_id in uploaded}
        vid_ids = list(id_map.keys())

        for i in range(0, len(vid_ids), 50):
            batch = vid_ids[i:i + 50]
            resp  = yt.videos().list(part="statistics,snippet", id=",".join(batch)).execute()
            for item in resp.get("items", []):
                vid_id = item["id"]
                views  = int(item["statistics"].get("viewCount", 0))
                title  = item["snippet"].get("title", vid_id)[:60]
                reached = history.setdefault(vid_id, [])
                for m in _MILESTONES:
                    if views >= m and m not in reached:
                        reached.append(m)
                        try:
                            from telegram_bot import notify_milestone
                            notify_milestone(title, views, m, vid_id)
                            _core.logger.info(f"Milestone: '{title}' hit {m:,} views")
                        except Exception:
                            pass

        state_store.save("milestones", history)
    except Exception as exc:
        _core.logger.debug(f"Milestone check failed: {exc}")


@router.post("/api/milestones/check")
async def trigger_milestone_check() -> JSONResponse:
    """Manually trigger a milestone check."""
    asyncio.create_task(asyncio.to_thread(_check_milestones_sync))
    return JSONResponse({"status": "started"})


@router.get("/api/milestones")
async def get_milestones() -> JSONResponse:
    import state_store
    history = state_store.load("milestones", {}, legacy=_MILESTONE_FILE)
    return JSONResponse({"milestones": history})


@router.get("/api/costs")
async def get_costs() -> JSONResponse:
    import cost_tracker
    return JSONResponse(cost_tracker.get_summary())


@router.get("/api/costs/history")
async def get_costs_history() -> JSONResponse:
    import cost_tracker
    return JSONResponse({"history": cost_tracker.get_all()})


@router.get("/api/costs/per-video")
async def get_costs_per_video() -> JSONResponse:
    import cost_tracker
    return JSONResponse({"videos": cost_tracker.get_per_video()})


@router.get("/api/costs/daily")
async def get_costs_daily(days: int = 30) -> JSONResponse:
    import cost_tracker
    return JSONResponse({"daily": cost_tracker.get_daily_totals(days)})


@router.post("/api/costs/backfill")
async def backfill_costs() -> JSONResponse:
    """Estimate and insert cost entries for existing videos that have no log yet."""
    import cost_tracker
    from config import CLAUDE_MODEL
    inserted = await asyncio.to_thread(
        cost_tracker.backfill_from_outputs, OUTPUT_DIR, CLAUDE_MODEL
    )
    summary = cost_tracker.get_summary()
    return JSONResponse({"inserted": inserted, "summary": summary})


@router.post("/api/costs/budget")
async def set_costs_budget(request: Request) -> JSONResponse:
    import channel_settings as _cs
    body = await request.json()
    budget = float(body.get("monthly_budget_usd", 50))
    settings = _cs.load()
    settings["monthly_budget_usd"] = budget
    _cs.save(settings)
    return JSONResponse({"status": "saved", "monthly_budget_usd": budget})


def _channel_scope(channel: str | None) -> tuple[str, str | None, bool, str]:
    """
    Resolve a query/body channel selector into (ch_key, canonical_cid, is_main, title).
    - None / '' / 'main' -> main channel
    - 'all' -> ('all', None, False, 'All channels')
    - role name ('meditation') or YouTube UC... id -> that channel
    """
    import channels as _ch
    raw = str(channel or "").strip()
    if raw == "all":
        return "all", None, False, "All channels"
    ch_key, is_main = _youtube._resolve_channel(raw or "main")
    cid = _ch.resolve(ch_key) or (None if ch_key == "main" else ch_key)
    title = _ch.channel_title(ch_key) or ("Main channel" if is_main else (cid or ch_key))
    return ch_key, cid, is_main, title


def _all_connected_channel_ids() -> list[str]:
    """Return every connected channel id from channels.json (fallback: ['main'])."""
    try:
        import channels as _ch
        ids = [c["id"] for c in _ch.list_channels() if c.get("connected")]
        if ids:
            return ids
    except Exception:
        pass
    return ["main"]


def _meditation_local_videos() -> list[dict]:
    """Scan Meditation Studio's output folder for uploaded videos & dates."""
    try:
        from meditation import settings as _ms
        root = _ms.load().out_root
        if not root.exists():
            return []
        out = []
        for d in root.iterdir():
            if not d.is_dir() or not d.name.startswith("med_"):
                continue
            vid = (d / "uploaded.txt").read_text(encoding="utf-8").strip() if (d / "uploaded.txt").exists() else None
            up_date = ""
            if (d / "publish_at.txt").exists():
                up_date = (d / "publish_at.txt").read_text(encoding="utf-8").strip()[:10]
            elif (d / "uploaded.txt").exists():
                import datetime as _dt
                up_date = _dt.datetime.fromtimestamp((d / "uploaded.txt").stat().st_mtime).strftime("%Y-%m-%d")
            seo_data = {}
            if (d / "seo.json").exists():
                try:
                    seo_data = json.loads((d / "seo.json").read_text(encoding="utf-8"))
                except Exception:
                    pass
            out.append({
                "slug": d.name,
                "video_id": vid,
                "upload_date": up_date,
                "keyword": seo_data.get("title") or seo_data.get("theme") or d.name,
            })
        return out
    except Exception:
        return []


@router.get("/api/goals")
async def get_goals(channel: str = "") -> JSONResponse:
    ch_key, cid, is_main, title = _channel_scope(channel or "main")
    summary = _goals.get_summary(channel_id="all" if ch_key == "all" else (cid or ch_key))
    summary["channel_title"] = title
    summary["channel_key"] = ch_key
    return JSONResponse(summary)


@router.post("/api/goals")
async def create_goal_endpoint(request: Request) -> JSONResponse:
    body = await request.json()
    raw_ch = body.get("channel_id") or body.get("channel") or "main"
    ch_key, cid, _, _ = _channel_scope(raw_ch)
    target_cid = cid or (None if ch_key in ("main", "all") else ch_key)
    try:
        g = _goals.create_goal(
            goal_type=body["type"],
            target=float(body["target"]),
            title=body.get("title", ""),
            deadline=body.get("deadline", ""),
            notes=body.get("notes", ""),
            channel_id=target_cid,
        )
        await _core._broadcast({"type": "goals_update", "channel_id": target_cid,
                                "goals": _goals.get_summary(channel_id=target_cid or "main")})
        return JSONResponse(g)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@router.delete("/api/goals/{goal_id}")
async def delete_goal_endpoint(goal_id: str, channel: str = "") -> JSONResponse:
    existing = _goals.get_goal(goal_id)
    ok = _goals.delete_goal(goal_id)
    ch = channel or (existing.get("channel_id") if existing else None) or "main"
    ch_key, cid, _, _ = _channel_scope(ch)
    await _core._broadcast({"type": "goals_update", "channel_id": cid,
                            "goals": _goals.get_summary(channel_id=cid or ch_key)})
    return JSONResponse({"deleted": ok})


@router.patch("/api/goals/{goal_id}")
async def update_goal_endpoint(goal_id: str, request: Request) -> JSONResponse:
    body = await request.json()
    g = _goals.update_goal(goal_id, **body)
    if not g:
        return JSONResponse({"error": "not found"}, status_code=404)
    cid = g.get("channel_id")
    await _core._broadcast({"type": "goals_update", "channel_id": cid,
                            "goals": _goals.get_summary(channel_id=cid or "main")})
    return JSONResponse(g)


@router.post("/api/goals/analyze")
async def analyze_channel_goals(request: Request, channel: str = "") -> JSONResponse:
    """Agent analyzes the selected channel's real state and auto-creates smart personalized goals."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    raw_ch = channel or (body or {}).get("channel") or (body or {}).get("channel_id") or "main"
    ch_key, cid, _, title = _channel_scope(raw_ch)
    target_cid = cid or (None if ch_key == "main" else ch_key)
    stats = await asyncio.to_thread(_build_goal_stats, ch_key, True)
    ins   = _agent.get_insights(channel_id=target_cid)
    result = await asyncio.to_thread(_goals.analyze_and_generate_goals, stats, ins, target_cid)
    result["channel_title"] = title
    await _core._broadcast({"type": "goals_update", "channel_id": target_cid,
                            "goals": _goals.get_summary(channel_id=target_cid or "main")})
    return JSONResponse(result)


@router.post("/api/goals/check")
async def trigger_goal_check(request: Request, channel: str = "") -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        body = {}
    raw_ch = channel or (body or {}).get("channel") or (body or {}).get("channel_id") or "main"
    ch_key, cid, _, title = _channel_scope(raw_ch)
    target_cid = cid or (None if ch_key in ("main", "all") else ch_key)
    newly = await asyncio.to_thread(_run_goal_check, ch_key)
    summary = _goals.get_summary(channel_id="all" if ch_key == "all" else (target_cid or "main"))
    summary["channel_title"] = title
    return JSONResponse({"newly_completed": len(newly), "goals": summary})


def _get_cached_analytics_for(ch_key: str, cid: str | None, is_main: bool, fetch_if_missing: bool = False) -> dict:
    """Return cached analytics for a channel, optionally fetching live data if missing."""
    data = _core._cached_analytics if is_main else (_core._channel_analytics_cache.get(cid or ch_key) or {})
    if data and data.get("connected", True):
        return data
    if fetch_if_missing:
        try:
            import channels as _ch
            if _ch.is_connected(ch_key):
                fresh = {"connected": True, **_youtube._fetch_full_analytics(ch_key)}
                if is_main:
                    _core._cached_analytics = fresh
                if cid:
                    _core._channel_analytics_cache[cid] = fresh
                return fresh
        except Exception as exc:
            _core.logger.debug(f"goal stats analytics fetch skipped for {ch_key}: {exc}")
    return data or {}


def _build_goal_stats(channel: str | None = None, fetch_if_missing: bool = False) -> dict:
    """Collect current channel stats into the unified stats dict used by the goal system."""
    import channels as _ch
    ch_key, cid, is_main, _ = _channel_scope(channel or "main")
    med_cid = _ch.resolve("meditation")
    stats: dict = {}
    try:
        if is_main:
            vids = _core._scan_videos()
            stats["upload_count"]    = sum(1 for v in vids if v.get("video_id"))
            stats["monthly_uploads"] = _count_monthly_uploads(vids)
        elif cid and med_cid and cid == med_cid:
            mvids = _meditation_local_videos()
            stats["upload_count"]    = sum(1 for v in mvids if v.get("video_id"))
            stats["monthly_uploads"] = _count_monthly_uploads(mvids)
    except Exception:
        pass
    try:
        import cost_tracker as _ct
        cs = _ct.get_summary()
        stats["monthly_api_cost"] = cs.get("this_month_cost_usd", 0)
    except Exception:
        pass

    an = _get_cached_analytics_for(ch_key, cid, is_main, fetch_if_missing=fetch_if_missing)
    if an:
        ca  = an.get("channel_analytics", {}) or {}
        ch  = an.get("channel", {}) or {}
        stats["subscribers"]   = int(ch.get("subscribers", 0) or 0)
        stats["total_views"]   = int(ch.get("total_views", 0) or 0)
        yt_vid_count = int(ch.get("video_count", 0) or 0)
        if yt_vid_count > stats.get("upload_count", 0):
            stats["upload_count"] = yt_vid_count
        stats["watch_hours"]   = round(float(ca.get("estimatedMinutesWatched", 0) or 0) / 60, 1)
        stats["monthly_views"] = int(ca.get("views", 0) or 0)
        stats["ctr"]           = float(ca.get("impressionClickThroughRate", 0) or 0) / 100
        sub_pct = min(100, stats["subscribers"] / 10)
        wh_pct  = min(100, stats["watch_hours"] / 40)
        stats["ypp_pct"] = round(min(sub_pct, wh_pct), 1)
        pvdata = an.get("videos", []) or []
        if pvdata:
            stats["total_likes"]    = sum(int(v.get("likes", 0) or 0) for v in pvdata)
            stats["total_comments"] = sum(int(v.get("comments", 0) or 0) for v in pvdata)
            total_v = sum(int(v.get("views", 0) or 0) for v in pvdata)
            stats["avg_views_per_video"] = total_v // len(pvdata)
            if not stats.get("monthly_uploads"):
                stats["monthly_uploads"] = _count_monthly_uploads(
                    [{"upload_date": (v.get("published_at") or "")[:10]} for v in pvdata]
                )
    return stats


def _run_goal_check(channel: str | None = None) -> list[dict]:
    """Collect current stats for *channel* (or all channels if 'all') and run goal completion check."""
    if channel == "all":
        all_newly: list[dict] = []
        for cid in _all_connected_channel_ids():
            all_newly.extend(_run_goal_check(cid))
        return all_newly
    ch_key, cid, _, title = _channel_scope(channel or "main")
    target_cid = cid or (None if ch_key == "main" else ch_key)
    stats = _build_goal_stats(ch_key)
    newly = _goals.check_all_goals(stats, channel_id=target_cid or "main")
    for g in newly:
        try:
            from telegram_bot import notify_goal_complete
            notify_goal_complete(f"[{title}] {g['title']}", g["target"], g["unit"])
        except Exception:
            pass
        try:
            asyncio.get_event_loop().call_soon_threadsafe(
                asyncio.ensure_future,
                _core._broadcast({"type": "goal_completed", "channel_id": target_cid, "goal": g,
                                  "goals": _goals.get_summary(channel_id=target_cid or "main")})
            )
        except Exception:
            pass
    return newly


def _count_monthly_uploads(vids: list) -> int:
    import datetime as _dt
    month = _dt.datetime.now().strftime("%Y-%m")
    return sum(1 for v in vids if (v.get("upload_date") or "").startswith(month))


async def _goal_checker_loop() -> None:
    """
    Check goals for EVERY connected channel every hour.
    Every 4th run (~4 hours) also re-fetch YouTube Analytics per channel so watch_hours
    and subscriber counts stay real, not stale.
    """
    _run_count = 0
    while True:
        try:
            await asyncio.sleep(3600)
            _run_count += 1
            for cid in _all_connected_channel_ids():
                ch_key, canon_cid, is_main, _ = _channel_scope(cid)
                if _run_count % 4 == 0:
                    try:
                        import channels as _ch
                        if _ch.is_connected(ch_key):
                            data = await asyncio.to_thread(_youtube._fetch_full_analytics, ch_key)
                            payload = {"connected": True, **data}
                            if is_main:
                                _core._cached_analytics = payload
                            if canon_cid:
                                _core._channel_analytics_cache[canon_cid] = payload
                            _core.logger.info(f"Goal checker: refreshed analytics for {ch_key}")
                    except Exception as exc:
                        _core.logger.debug(f"Goal checker analytics refresh ({ch_key}): {exc}")
                await asyncio.to_thread(_run_goal_check, ch_key)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            _core.logger.debug(f"Goal checker error: {exc}")


_AGENT_SETTINGS_FILE = BASE / "agent_settings.json"


_AGENT_LEARN_DEFAULT = {
    "auto_learn":         True,
    "interval_hours":     6,
    "auto_analyze_goals": True,    # run goal analysis after each learn cycle
    "last_learn_at":      "",
    "last_learn_count":   0,
    "next_learn_at":      "",
}


def _agent_settings_load() -> dict:
    if _AGENT_SETTINGS_FILE.exists():
        try:
            saved = json.loads(_AGENT_SETTINGS_FILE.read_text(encoding="utf-8"))
            return {**_AGENT_LEARN_DEFAULT, **saved}
        except Exception:
            pass
    return dict(_AGENT_LEARN_DEFAULT)


def _agent_settings_save(s: dict) -> None:
    _atomic_write_text(_AGENT_SETTINGS_FILE, json.dumps(s, indent=2, ensure_ascii=False))


async def _agent_auto_learn_loop() -> None:
    """
    Periodically pull YouTube stats into agent memory and run goal check.
    Interval is read from agent_settings.json so it can be changed at runtime.
    Fires once on startup after a short delay, then on the configured schedule.
    """
    import datetime as _dt

    # Initial delay — wait 60 s so the server is fully up before the first run
    await asyncio.sleep(60)

    while True:
        cfg = _agent_settings_load()
        if not cfg.get("auto_learn", True):
            # Auto-learn disabled — sleep a bit and re-check the setting
            await asyncio.sleep(300)
            continue

        try:
            _core.logger.info("Agent auto-learn: starting scheduled learn cycle for all channels")
            await _core._broadcast({"type": "log", "level": "INFO",
                              "text": "🤖 Agent: auto-learn cycle starting across connected channels…"})
            for cid in _all_connected_channel_ids():
                await _agent_learn_task(channel=cid)

                cfg = _agent_settings_load()   # reload in case changed
                if cfg.get("auto_analyze_goals", True):
                    ch_key, canon_cid, _, title = _channel_scope(cid)
                    target_cid = canon_cid or (None if ch_key == "main" else ch_key)
                    stats = await asyncio.to_thread(_build_goal_stats, ch_key)
                    ins   = _agent.get_insights(channel_id=target_cid)
                    result = await asyncio.to_thread(_goals.analyze_and_generate_goals, stats, ins, target_cid)
                    new_count = len(result.get("created", []))
                    if new_count:
                        await _core._broadcast({"type": "goals_update", "channel_id": target_cid,
                                          "goals": _goals.get_summary(channel_id=target_cid or "main")})
                        await _core._broadcast({
                            "type": "log", "level": "INFO",
                            "text": f"🎯 Agent [{title}]: created {new_count} new goal(s) from analysis",
                        })

            # Record last-run time and schedule next
            now_iso = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None).isoformat()
            interval_h = int(cfg.get("interval_hours", 6))
            next_iso = (_dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) +
                        _dt.timedelta(hours=interval_h)).isoformat()
            cfg["last_learn_at"] = now_iso
            cfg["next_learn_at"] = next_iso
            _agent_settings_save(cfg)

            await _core._broadcast({
                "type":          "agent_status",
                "last_learn_at": now_iso,
                "next_learn_at": next_iso,
                "interval_hours": interval_h,
                "auto_learn":    True,
            })
            _core.logger.info(f"Agent auto-learn: done. Next run at {next_iso}")

        except asyncio.CancelledError:
            break
        except Exception as exc:
            _core.logger.warning(f"Agent auto-learn loop error: {exc}")

        # Sleep until next cycle
        cfg = _agent_settings_load()
        interval_h = int(cfg.get("interval_hours", 6))
        await asyncio.sleep(interval_h * 3600)


@router.get("/api/agent/settings")
async def get_agent_settings() -> JSONResponse:
    return JSONResponse(_agent_settings_load())


@router.post("/api/agent/settings")
async def save_agent_settings(request: Request) -> JSONResponse:
    body = await request.json()
    cfg  = _agent_settings_load()
    allowed = {"auto_learn", "interval_hours", "auto_analyze_goals"}
    for k, v in body.items():
        if k in allowed:
            cfg[k] = v
    _agent_settings_save(cfg)
    return JSONResponse(cfg)


@router.get("/api/agent/insights")
async def get_agent_insights(channel: str = "") -> JSONResponse:
    cfg = _agent_settings_load()
    ch_key, cid, _, title = _channel_scope(channel or "main")
    target_cid = cid or (None if ch_key == "main" else ch_key)
    return JSONResponse({
        "channel_id":         target_cid,
        "channel_title":      title,
        "insights":           _agent.get_insights(channel_id=target_cid),
        "top_topics":         _agent.get_top_topics(15, channel_id=target_cid),
        "recommendations":    _agent.get_recommendations(6, channel_id=target_cid),
        "memory_size":        len(_agent.get_all(channel_id=target_cid).get("videos", {})),
        "auto_learn":         cfg.get("auto_learn", True),
        "interval_hours":     cfg.get("interval_hours", 6),
        "auto_analyze_goals": cfg.get("auto_analyze_goals", True),
        "last_learn_at":      cfg.get("last_learn_at", ""),
        "next_learn_at":      cfg.get("next_learn_at", ""),
    })


@router.post("/api/agent/learn")
async def trigger_agent_learn(request: Request, channel: str = "") -> JSONResponse:
    """Pull latest per-video stats from YouTube for the selected channel and update agent memory."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    raw_ch = channel or (body or {}).get("channel") or (body or {}).get("channel_id") or "main"
    asyncio.create_task(_agent_learn_task(channel=raw_ch))
    return JSONResponse({"status": "started", "channel": raw_ch})


def _fetch_channel_video_records_sync(ch_key: str, is_main: bool, target_cid: str | None) -> list[dict]:
    """
    Fetch real YouTube video stats for ANY connected channel.
    1. Prefers the channel's own OAuth uploads playlist via channels.youtube(ch_key)
       so Meditation / extra channels work even when videos aren't in main OUTPUT_DIR.
    2. Merges local metadata (script word counts for main, seo/theme for meditation).
    3. Falls back to YOUTUBE_API_KEY + local OUTPUT_DIR scan for main if OAuth is unavailable.
    """
    import channels as _ch
    local_map: dict[str, dict] = {}
    if is_main:
        for v in _core._scan_videos():
            if v.get("video_id"):
                local_map[v["video_id"]] = v
    else:
        med_cid = _ch.resolve("meditation")
        if target_cid and med_cid and target_cid == med_cid:
            for v in _meditation_local_videos():
                if v.get("video_id"):
                    local_map[v["video_id"]] = v

    yt = None
    vid_ids: list[str] = []
    if _ch.is_connected(ch_key):
        try:
            yt = _ch.youtube(ch_key)
            ch_resp = yt.channels().list(part="contentDetails", mine=True).execute()
            items = ch_resp.get("items") or []
            uploads_pl = (items[0].get("contentDetails") or {}).get("relatedPlaylists", {}).get("uploads") if items else None
            if uploads_pl:
                pl_resp = yt.playlistItems().list(part="contentDetails", playlistId=uploads_pl, maxResults=50).execute()
                vid_ids = [it["contentDetails"]["videoId"] for it in pl_resp.get("items") or []
                           if (it.get("contentDetails") or {}).get("videoId")]
        except Exception as exc:
            _core.logger.debug(f"OAuth uploads lookup failed for {ch_key}: {exc}")
            yt = None

    # Merge any local video_ids not already in the latest 50 uploads
    for vid in local_map:
        if vid not in vid_ids:
            vid_ids.append(vid)

    if yt is None:
        from config import YOUTUBE_API_KEY
        if not YOUTUBE_API_KEY or not vid_ids:
            return []
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)

    if not vid_ids:
        return []

    records: list[dict] = []
    for i in range(0, len(vid_ids), 50):
        batch = vid_ids[i:i + 50]
        resp = yt.videos().list(part="statistics,snippet,contentDetails", id=",".join(batch)).execute()
        for item in resp.get("items", []):
            vid_id = item["id"]
            loc = local_map.get(vid_id) or {}
            slug = loc.get("slug") or f"yt_{vid_id}"
            title = (item.get("snippet") or {}).get("title") or slug.replace("_", " ")
            s = item.get("statistics", {})
            pub = (item.get("snippet") or {}).get("publishedAt", "")[:10]
            dur = _youtube._parse_iso_duration((item.get("contentDetails") or {}).get("duration", ""))
            script_words = 0
            if is_main and loc.get("slug"):
                sp = OUTPUT_DIR / loc["slug"] / "script.txt"
                if sp.exists():
                    try:
                        script_words = len(sp.read_text(encoding="utf-8").split())
                    except Exception:
                        pass
            records.append({
                "slug": slug,
                "keyword": loc.get("keyword") or title,
                "video_id": vid_id,
                "views": int(s.get("viewCount", 0) or 0),
                "likes": int(s.get("likeCount", 0) or 0),
                "comments": int(s.get("commentCount", 0) or 0),
                "duration_s": dur,
                "upload_date": pub,
                "script_words": script_words,
                "channel_id": target_cid,
            })
    return records


async def _agent_learn_task(channel: str | None = None) -> int:
    ch_key, cid, is_main, title = _channel_scope(channel or "main")
    target_cid = cid or (None if is_main else ch_key)
    await _core._task_start("agent_learn", "research", "", f"Agent [{title}]: syncing YouTube performance…")
    try:
        records = await asyncio.to_thread(_fetch_channel_video_records_sync, ch_key, is_main, target_cid)
        if not records:
            return 0

        # Layer in per-video YouTube Analytics when available (main channel OAuth)
        if is_main:
            try:
                import youtube_analytics as _yta
                for rec in records:
                    try:
                        extra = await asyncio.to_thread(
                            _yta.get_full_video_analytics, rec["video_id"], rec["upload_date"]
                        )
                    except Exception as exc:
                        _core.logger.debug(f"analytics fetch failed for {rec['slug']}: {exc}")
                        continue
                    if not extra:
                        continue
                    rec["ctr"] = extra.get("impressionClickThroughRate")
                    rec["impressions"] = extra.get("impressions")
                    rec["avg_view_duration_s"] = extra.get("averageViewDuration")
                    rec["avg_percentage_viewed"] = extra.get("averageViewPercentage")
                    rec["retention_curve"] = extra.get("retention_curve") or None
                    rec["traffic_sources"] = extra.get("traffic_sources") or None
                    rec["subscribers_gained"] = extra.get("subscribersGained")
                    rec["shares"] = extra.get("shares")
                    rec["returning_viewers_pct"] = extra.get("returning_viewers_pct")
            except Exception as exc:
                _core.logger.debug(f"per-video analytics layer skipped: {exc}")

        count = await asyncio.to_thread(_agent.record_batch, records, target_cid)
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"🤖 Agent [{title}]: learned from {count} videos"})
        await _core._broadcast({"type": "agent_updated",
                          "channel_id": target_cid,
                          "insights": _agent.get_insights(channel_id=target_cid),
                          "recommendations": _agent.get_recommendations(channel_id=target_cid),
                          "memory_size": len(_agent.get_all(channel_id=target_cid).get("videos", {}))})

        if is_main:
            try:
                import self_optimize as _so
                n_learnings = await asyncio.to_thread(_so.refresh_learnings)
                if n_learnings:
                    await _core._broadcast({"type": "log", "level": "INFO",
                                      "text": f"🧠 Self-Optimization: {n_learnings} new learning(s) from variant performance"})
            except Exception as exc:
                _core.logger.debug(f"Self-optimization refresh skipped: {exc}")

        # Also run goal check with fresh data for this channel
        await asyncio.to_thread(_run_goal_check, ch_key)
        return count
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Agent learn [{title}] failed: {exc}"})
        return 0
    finally:
        await _core._task_end("agent_learn")


def _resolve_mine(channel: str | None) -> str | None:
    import channels as _ch
    if not channel or channel == "all":
        return None
    return _ch.resolve(channel) or channel


@router.get("/api/competitors")
async def list_competitors(channel: str = "all") -> JSONResponse:
    """Tracked competitors (+ their recent videos), optionally only those tracked for one of MY channels."""
    import db as _db
    import competitor as _comp
    mine = _resolve_mine(channel)
    rows = _db.get_competitor_channels()
    for r in rows:
        r["owner"] = _comp.owner_of(r["channel_id"])
    top_videos = _db.get_top_competitor_videos(limit=60, since_days=30)
    if mine:
        rows = [r for r in rows if r["owner"] == mine]
        ids = {r["channel_id"] for r in rows}
        top_videos = [v for v in top_videos if v.get("channel_id") in ids]
    return JSONResponse({"channels": rows, "top_videos": top_videos[:30], "auto_scan": _auto_scan_status(),
                         "channel": mine})


@router.post("/api/competitors/{channel_id}/owner")
async def set_competitor_owner(channel_id: str, request: Request) -> JSONResponse:
    """Move a tracked competitor to another of my channels: {"channel": "<my channel id>"}."""
    import channel_settings as _cs
    import channels as _ch
    body = await request.json()
    mine = _resolve_mine(body.get("channel"))
    if not mine or not _ch.known(mine):
        return JSONResponse({"error": "unknown channel"}, status_code=400)
    owners = dict(_cs.get("competitor_owner", {}) or {})
    owners[channel_id] = mine
    _cs.save({"competitor_owner": owners})
    return JSONResponse({"ok": True, "owner": mine})


def _auto_scan_status() -> dict:
    import channel_settings as _cs
    s = _cs.load()
    nxt = _scan_state.get("next_at")
    return {"enabled": bool(s.get("competitor_scan_enabled", True)),
            "interval_hours": int(s.get("competitor_scan_interval_hours", 12) or 12),
            "last_at": _scan_state.get("last_at"),
            "next_at": nxt if s.get("competitor_scan_enabled", True) and s.get("competitor_channel_ids") else None,
            "running": "competitor_scan" in _core._active_tasks}


@router.post("/api/competitors/auto-scan")
async def set_auto_scan(request: Request) -> JSONResponse:
    """Turn the automatic competitor scan on/off and set its interval: {"enabled": bool, "interval_hours": int}."""
    import channel_settings as _cs
    try:
        body = await request.json()
    except Exception:
        body = {}
    upd = {}
    if "enabled" in body:
        upd["competitor_scan_enabled"] = bool(body["enabled"])
    if "interval_hours" in body:
        try:
            upd["competitor_scan_interval_hours"] = max(1, min(168, int(body["interval_hours"])))
        except (TypeError, ValueError):
            return JSONResponse({"error": "interval_hours must be a whole number of hours"}, status_code=400)
    if upd:
        _cs.save(upd)
        _scan_state["next_at"] = None              # reschedule from now with the new settings
    st = _auto_scan_status()
    await _core._broadcast({"type": "log", "level": "INFO",
                            "text": "Competitor auto-scan " + (f"ON — every {st['interval_hours']} h" if st["enabled"]
                                                               else "OFF (Scan Now still works)")})
    return JSONResponse(st)


@router.get("/api/competitors/suggest")
async def suggest_competitors(channel: str = "main") -> JSONResponse:
    """
    Candidate channels to track, found from the channel's own seed topics —
    removes the "I don't have 5-10 handles memorized" friction that leaves
    the Competitor Intelligence Engine sitting idle with zero channels.
    """
    import channels as _ch
    import competitor as _comp
    mine = _resolve_mine(channel) or _ch.resolve("main")
    seeds = None
    try:
        if mine and _ch.known(mine):
            prof = _ch.load_profile(mine)
            seeds = (prof.get("seed_topics") or []) or ([prof["niche"]] if prof.get("niche") else None)
    except Exception:
        seeds = None
    suggestions = await asyncio.to_thread(_comp.suggest_channels, seeds)
    return JSONResponse({"suggestions": suggestions, "channel": mine})


@router.post("/api/competitors/add")
async def add_competitor(request: Request) -> JSONResponse:
    """Body: {"channel": "@handle | URL | UC..."}"""
    body = await request.json()
    handle = (body.get("channel") or "").strip()
    if not handle:
        return JSONResponse({"error": "channel is required"}, status_code=400)
    import competitor as _comp
    import channel_settings as _cs
    meta = await asyncio.to_thread(_comp.add_competitor_channel, handle)
    if not meta:
        return JSONResponse({"error": f"Could not resolve channel: {handle}"}, status_code=404)
    settings = _cs.load()
    ids = list(settings.get("competitor_channel_ids", []) or [])
    if meta["channel_id"] not in ids:
        ids.append(meta["channel_id"])
    owners = dict(settings.get("competitor_owner", {}) or {})
    mine = _resolve_mine(body.get("for_channel"))
    if mine:
        owners[meta["channel_id"]] = mine
    _cs.save({"competitor_channel_ids": ids, "competitor_owner": owners})
    return JSONResponse({"added": {**meta, "owner": owners.get(meta["channel_id"])}})


@router.delete("/api/competitors/{channel_id}")
async def remove_competitor(channel_id: str) -> JSONResponse:
    import channel_settings as _cs
    settings = _cs.load()
    ids = [c for c in (settings.get("competitor_channel_ids", []) or []) if c != channel_id]
    settings["competitor_channel_ids"] = ids
    _cs.save(settings)
    return JSONResponse({"removed": channel_id})


@router.post("/api/competitors/scan")
async def trigger_competitor_scan() -> JSONResponse:
    asyncio.create_task(_competitor_scan_task())
    return JSONResponse({"status": "started"})


async def _competitor_scan_task() -> None:
    if "competitor_scan" in _core._active_tasks:
        return                                     # a scan is already running
    from datetime import datetime as _dt
    _scan_state["last_at"] = _dt.now().isoformat(timespec="seconds")
    try:
        import state_store
        state_store.save("competitor_scan_last", {"at": _scan_state["last_at"]})
    except Exception:
        pass
    await _core._task_start("competitor_scan", "research", "", "Competitor Intelligence: scanning tracked channels…")
    try:
        import competitor as _comp
        result = await asyncio.to_thread(_comp.run_competitor_scan)
        await _core._broadcast({
            "type": "log", "level": "INFO",
            "text": (f"🔎 Competitor scan: {result['channels_checked']} channel(s), "
                      f"{result['videos_seen']} video(s), "
                      f"{len(result['top_videos'])} flagged for deep analysis"),
        })
        await _core._broadcast({"type": "competitors_updated", "top_videos": result["top_videos"]})

        # Telegram alert for genuinely-viral, replicate-worthy, low-saturation finds
        try:
            import telegram_bot as _tg
            for v in result["top_videos"]:
                a = v.get("analysis", {})
                if a.get("is_genuinely_viral") and a.get("should_replicate") and a.get("saturation_risk") != "high":
                    await asyncio.to_thread(_tg.send,
                        f"🕵️ <b>Competitor video breaking out</b>\n\n"
                        f"<b>{_tg.esc(v['channel_title'])}</b>: {_tg.esc(v['title'][:80])}\n"
                        f"👁 {v['views']:,} views ({v['views_per_hour']:.0f}/hr)\n\n"
                        f"<b>Why:</b> {_tg.esc(a.get('why_growing', ''))}\n"
                        f"<b>Replicate:</b> {_tg.esc(a.get('replicate_reasoning', ''))}\n"
                        f"<b>Saturation:</b> {_tg.esc(a.get('saturation_risk', 'unknown'))}"
                    )
        except Exception:
            pass
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR", "text": f"Competitor scan failed: {exc}"})
    finally:
        await _core._task_end("competitor_scan")


_scan_state: dict = {"last_at": None, "next_at": None}


async def _competitor_scan_loop() -> None:
    """
    Automatic competitor scan. Checks once a minute, so turning it on/off or
    changing the interval in the dashboard takes effect without a restart.
    """
    from datetime import datetime as _dt, timedelta as _td
    await asyncio.sleep(90)   # let the server finish starting up first
    try:                      # remember the last scan across restarts (no scan on every restart)
        import state_store
        _scan_state["last_at"] = _scan_state["last_at"] or (state_store.load("competitor_scan_last", {}) or {}).get("at")
    except Exception:
        pass
    while True:
        try:
            import channel_settings as _cs
            s = _cs.load()
            interval_h = max(1, int(s.get("competitor_scan_interval_hours", 12) or 12))
            if s.get("competitor_scan_enabled", True) and s.get("competitor_channel_ids"):
                now = _dt.now()
                if not _scan_state["next_at"]:
                    # first run after start/re-enable: scan now if never scanned or overdue
                    last = _scan_state["last_at"]
                    due = _dt.fromisoformat(last) + _td(hours=interval_h) if last else now
                    _scan_state["next_at"] = max(due, now).isoformat(timespec="seconds")
                if now >= _dt.fromisoformat(_scan_state["next_at"]):
                    _scan_state["next_at"] = (now + _td(hours=interval_h)).isoformat(timespec="seconds")
                    await _competitor_scan_task()
            else:
                _scan_state["next_at"] = None
        except asyncio.CancelledError:
            break
        except Exception as exc:
            _core.logger.warning(f"Competitor scan loop error: {exc}")
        await asyncio.sleep(60)


@router.get("/api/intelligence/summary")
async def intelligence_summary(channel: str = "main") -> JSONResponse:
    import growth_intelligence as gi
    return JSONResponse(await asyncio.to_thread(gi.summary, channel))


@router.post("/api/intelligence/ask")
async def intelligence_ask(request: Request) -> JSONResponse:
    """Body: {"question": "..."} — free-text growth question, grounded in real pipeline data."""
    body = await request.json()
    question = (body.get("question") or "").strip()
    if not question:
        return JSONResponse({"error": "question is required"}, status_code=400)
    import growth_intelligence as gi
    answer = await asyncio.to_thread(gi.ask, question, body.get("channel") or None)
    return JSONResponse({"question": question, "answer": answer, "channel": body.get("channel")})


@router.get("/api/engines")
async def engines_health() -> JSONResponse:
    """Every AI engine (LLM-backed and data-driven) with live status/analysis."""
    import engine_registry as er
    return JSONResponse(await asyncio.to_thread(er.get_all_engine_health))


@router.get("/api/audience-insights")
async def audience_insights_list() -> JSONResponse:
    import db as _db
    return JSONResponse({"insights": _db.get_audience_insights(limit=50)})


@router.post("/api/audience-insights/run")
async def audience_insights_run() -> JSONResponse:
    asyncio.create_task(_audience_insights_task())
    return JSONResponse({"status": "started"})


async def _audience_insights_task() -> None:
    await _core._task_start("audience_insights", "research", "", "Audience Insight Engine: analyzing recent video comments…")
    try:
        import audience_insights as _ai
        result = await asyncio.to_thread(_ai.run_audience_insights)
        await _core._broadcast({
            "type": "log", "level": "INFO",
            "text": (f"🗨️ Audience insights: analyzed {result['analyzed_count']} video(s), "
                      f"{result['skipped_no_signal']} skipped (not enough comments)"),
        })
        await _core._broadcast({"type": "audience_insights_done", "result": result})
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR", "text": f"Audience insight run failed: {exc}"})
    finally:
        await _core._task_end("audience_insights")
