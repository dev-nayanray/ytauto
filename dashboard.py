"""
Visual dashboard for the ytauto pipeline.

Run:  python dashboard.py
Open: http://127.0.0.1:8000
"""
import asyncio
import json
import logging

from jsonio import atomic_write_text as _atomic_write_text
import re
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Windows requires ProactorEventLoop for subprocess support
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE = Path(__file__).parent
sys.path.insert(0, str(BASE))
from config import OUTPUT_DIR, YOUTUBE_CLIENT_SECRETS, YOUTUBE_TOKEN_FILE, setup_logging

setup_logging()
OUTPUT_DIR.mkdir(exist_ok=True)

# Warn if token.json is missing the new spreadsheets scope (needs re-auth)
def _check_token_scopes() -> None:
    import json as _j
    if not YOUTUBE_TOKEN_FILE.exists():
        return
    try:
        scopes = _j.loads(YOUTUBE_TOKEN_FILE.read_text(encoding="utf-8")).get("scopes", [])
        missing = [s for s in [
            "https://www.googleapis.com/auth/spreadsheets",
        ] if s not in scopes]
        if missing:
            import logging as _log
            _log.getLogger(__name__).warning(
                "token.json is missing scopes: %s — "
                "delete token.json and restart to re-authenticate (opens browser once).",
                missing,
            )
    except Exception:
        pass

_check_token_scopes()

from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app_: FastAPI):  # type: ignore[override]
    tasks = [
        asyncio.create_task(_start_telegram_listener()),
        asyncio.create_task(_scheduler_loop()),
        asyncio.create_task(_milestone_checker_loop()),
        asyncio.create_task(_goal_checker_loop()),
        asyncio.create_task(_agent_auto_learn_loop()),
        asyncio.create_task(_competitor_scan_loop()),
    ]
    yield
    for t in tasks:
        t.cancel()

app = FastAPI(title="ytauto Dashboard", lifespan=lifespan)

# Every route, the /output static files and the /ws websocket require auth —
# see security.py (DASHBOARD_TOKEN, or loopback-only when it isn't set).
from security import DashboardAuthMiddleware
app.add_middleware(DashboardAuthMiddleware)

app.mount("/output", StaticFiles(directory=str(OUTPUT_DIR)), name="output")
_tmpl = Jinja2Templates(directory=str(BASE / "templates"))

_ws_clients: list[WebSocket] = []
_running: bool = False
_stop_requested: bool = False
_oauth_running: bool = False
_current_keyword: str = ""
_cached_analytics: dict = {}
_active_tasks: dict[str, dict] = {}   # task_id -> {type, slug, description, started_at}


# ── Active task tracker ────────────────────────────────────────────────────────

import time as _time

async def _task_start(task_id: str, task_type: str, slug: str, description: str) -> None:
    _active_tasks[task_id] = {
        "type": task_type, "slug": slug,
        "description": description,
        "started_at": _time.time(),
    }
    await _broadcast({"type": "tasks_update", "tasks": list(_active_tasks.values())})


async def _task_end(task_id: str) -> None:
    _active_tasks.pop(task_id, None)
    await _broadcast({"type": "tasks_update", "tasks": list(_active_tasks.values())})


# ── Broadcast ──────────────────────────────────────────────────────────────────

async def _broadcast(msg: dict) -> None:
    dead: list[WebSocket] = []
    for ws in list(_ws_clients):
        try:
            await ws.send_json(msg)
        except Exception:
            dead.append(ws)
    for ws in dead:
        if ws in _ws_clients:
            _ws_clients.remove(ws)


# ── Video metadata scanner ─────────────────────────────────────────────────────

def _scan_videos() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not OUTPUT_DIR.exists():
        return result
    try:
        import db as _db
        _states = {r["slug"]: r for r in _db.get_video_states()}
    except Exception:
        _states = {}
    for d in sorted(OUTPUT_DIR.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        clips = len(list((d / "clips").glob("*.mp4"))) if (d / "clips").exists() else 0
        v: dict[str, Any] = {
            "slug": d.name,
            "keyword": d.name.replace("_", " "),
            "stages": {
                "research":  True,
                "script":    (d / "script.txt").exists(),
                "voice":     (d / "voice.mp3").exists(),
                "visuals":   clips >= 1,
                "assemble":  (d / "video.mp4").exists(),
                "seo":       (d / "seo.json").exists(),
                "thumbnail": (d / "thumbnail.jpg").exists(),
                "upload":    (d / "uploaded.txt").exists(),
            },
            "clips_count":   clips,
            "thumbnail_url": f"/output/{d.name}/thumbnail.jpg" if (d / "thumbnail.jpg").exists() else None,
            "title":     None,
            "video_id":  None,
            "size_mb":   None,
        }
        if (d / "seo.json").exists():
            try:
                seo = json.loads((d / "seo.json").read_text(encoding="utf-8"))
                v["title"] = seo.get("title")
            except Exception:
                pass
        if (d / "uploaded.txt").exists():
            v["video_id"] = (d / "uploaded.txt").read_text(encoding="utf-8").strip()
        if (d / "publish_at.txt").exists():
            v["publish_at"] = (d / "publish_at.txt").read_text(encoding="utf-8").strip()
        if (d / "video.mp4").exists():
            v["size_mb"] = round((d / "video.mp4").stat().st_size / 1_048_576, 1)
        # Short metadata
        short_dir = d / "short"
        v["has_short"]       = (short_dir / "video.mp4").exists()
        v["short_video_id"]  = (short_dir / "uploaded.txt").read_text(encoding="utf-8").strip() \
                                if (short_dir / "uploaded.txt").exists() else None
        v["short_script"]    = (short_dir / "script.txt").exists()
        # Upload date from uploaded.txt modification time
        uploaded_file = d / "uploaded.txt"
        if uploaded_file.exists():
            import datetime as _dtt
            v["upload_date"] = _dtt.datetime.fromtimestamp(
                uploaded_file.stat().st_mtime).strftime("%Y-%m-%d")
        else:
            v["upload_date"] = None
        st = _states.get(d.name) or {}
        v["state"] = st.get("state")            # db.VIDEO_STATES, None for pre-state videos
        v["last_error"] = st.get("last_error")
        if st.get("keyword"):
            v["keyword"] = st["keyword"]        # real keyword, punctuation intact
        result.append(v)
    return result


# ── HTTP routes ────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return _tmpl.TemplateResponse("index.html", {"request": request})


def _secrets_type() -> str:
    """Return 'installed', 'web', or 'missing'."""
    if not YOUTUBE_CLIENT_SECRETS.exists():
        return "missing"
    try:
        raw = json.loads(YOUTUBE_CLIENT_SECRETS.read_text(encoding="utf-8"))
        if "installed" in raw:
            return "installed"
        if "web" in raw:
            return "web"
    except Exception:
        pass
    return "unknown"


@app.get("/api/status")
async def get_status() -> JSONResponse:
    stype = _secrets_type()
    token_ok = YOUTUBE_TOKEN_FILE.exists()
    secrets_ok = stype == "installed"
    return JSONResponse({
        "running":       _running,
        "videos":        _scan_videos(),
        "token_ok":      token_ok,
        "secrets_ok":    secrets_ok,
        "secrets_type":  stype,
    })


@app.get("/api/youtube/channel")
async def get_channel() -> JSONResponse:
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"connected": False, "reason": "no_token"})
    try:
        info = await asyncio.to_thread(_fetch_channel_info)
        return JSONResponse({"connected": True, **info})
    except Exception as e:
        return JSONResponse({"connected": False, "reason": str(e)})


def _fetch_channel_info() -> dict:
    from upload import get_youtube_service
    yt = get_youtube_service()
    resp = yt.channels().list(part="snippet,statistics", mine=True).execute()
    items = resp.get("items", [])
    if not items:
        return {}
    ch = items[0]
    snippet = ch["snippet"]
    stats = ch.get("statistics", {})
    return {
        "channel_id":       ch["id"],
        "title":            snippet["title"],
        "thumbnail":        (snippet.get("thumbnails", {}).get("high", {}).get("url")
                             or snippet.get("thumbnails", {}).get("default", {}).get("url")),
        "subscriber_count": int(stats.get("subscriberCount", 0)),
        "subscriberCount":  str(stats.get("subscriberCount", 0)),  # camelCase alias for template
        "video_count":      int(stats.get("videoCount", 0)),
        "view_count":       int(stats.get("viewCount", 0)),
    }


@app.post("/api/youtube/reauth")
async def youtube_reauth() -> JSONResponse:
    """Delete token.json and re-run full OAuth to pick up new scopes."""
    if YOUTUBE_TOKEN_FILE.exists():
        YOUTUBE_TOKEN_FILE.unlink()
        logger.info("token.json deleted — re-auth required")
    return await youtube_connect()


@app.post("/api/youtube/connect")
async def youtube_connect() -> JSONResponse:
    global _oauth_running
    if not YOUTUBE_CLIENT_SECRETS.exists():
        return JSONResponse({"error": "client_secrets.json not found"}, status_code=400)
    if _oauth_running:
        return JSONResponse({"error": "OAuth already in progress"}, status_code=409)
    _oauth_running = True
    asyncio.create_task(_oauth_task())
    return JSONResponse({"status": "started"})


async def _oauth_task() -> None:
    global _oauth_running
    try:
        await _broadcast({"type": "log", "level": "INFO",
                          "text": "Opening browser for YouTube OAuth consent..."})
        await asyncio.to_thread(_run_blocking_oauth)
        info = await asyncio.to_thread(_fetch_channel_info)
        await _broadcast({
            "type":     "youtube_connected",
            "success":  True,
            "token_ok": True,
            "channel":  info,
        })
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"YouTube connected: {info.get('title', 'channel')}"})
    except Exception as exc:
        await _broadcast({"type": "youtube_connected", "success": False, "error": str(exc)})
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"YouTube OAuth failed: {exc}"})
    finally:
        _oauth_running = False


def _run_blocking_oauth() -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow
    from upload import SCOPES
    flow = InstalledAppFlow.from_client_secrets_file(str(YOUTUBE_CLIENT_SECRETS), SCOPES)
    creds = flow.run_local_server(port=0)
    YOUTUBE_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")


def _safe_video_dir(slug: str) -> Path | None:
    """Resolve OUTPUT_DIR/<slug>, refusing anything that escapes OUTPUT_DIR."""
    if not slug or "/" in slug or "\\" in slug or slug in (".", ".."):
        return None
    d = (OUTPUT_DIR / slug).resolve()
    try:
        d.relative_to(OUTPUT_DIR.resolve())
    except ValueError:
        return None
    return d


@app.post("/api/upload/{slug}")
async def manual_upload(slug: str, approved: bool = False) -> JSONResponse:
    video_dir = _safe_video_dir(slug)
    if video_dir is None or not video_dir.exists():
        return JSONResponse({"error": "Video not found"}, status_code=404)
    video_path = video_dir / "video.mp4"
    seo_path   = video_dir / "seo.json"
    if not video_path.exists():
        return JSONResponse({"error": "video.mp4 not assembled yet"}, status_code=400)
    if not seo_path.exists():
        return JSONResponse({"error": "seo.json not found — run pipeline first"}, status_code=400)
    if (video_dir / "uploaded.txt").exists():
        vid = (video_dir / "uploaded.txt").read_text(encoding="utf-8").strip()
        return JSONResponse({"status": "already_uploaded", "video_id": vid})
    if f"upload:{slug}" in _active_tasks:
        return JSONResponse({"error": "upload already in progress"}, status_code=409)
    from upload import publish_guard
    ok, reason = publish_guard(video_dir, approved=approved)
    if not ok:
        return JSONResponse({"error": reason}, status_code=409)
    asyncio.create_task(_manual_upload_task(slug, video_dir, approved=approved))
    return JSONResponse({"status": "upload_started", "slug": slug})


async def _manual_upload_task(slug: str, video_dir: Path, approved: bool = False) -> bool:
    """Upload one video. Returns True on success. Records failures for the review queue."""
    await _task_start(f"upload:{slug}", "upload", slug, f"Uploading: {slug.replace('_',' ')}")
    try:
        label = slug.replace("_", " ")
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Manual upload starting: {label}"})
        import json as _json
        from datetime import datetime, timedelta, timezone
        seo = _json.loads((video_dir / "seo.json").read_text(encoding="utf-8"))
        publish_at = datetime.now(timezone.utc) + timedelta(hours=2)
        video_id = await asyncio.to_thread(
            _blocking_upload, video_dir / "video.mp4",
            video_dir / "thumbnail.jpg", seo, publish_at, video_dir, approved,
        )
        (video_dir / "last_upload_error.txt").unlink(missing_ok=True)
        # Only now that the upload really succeeded is the approval final.
        held = video_dir / "held_for_review.json"
        if approved and held.exists():
            held.rename(video_dir / "approved_for_review.json")
        try:
            import db as _db
            if approved:
                _db.set_video_state(slug, "approved")
            pa = video_dir / "publish_at.txt"
            _db.set_video_state(slug, "scheduled", video_id=video_id,
                                publish_at=pa.read_text(encoding="utf-8").strip() if pa.exists() else None)
        except Exception:
            pass
        await _broadcast({
            "type":     "upload_complete",
            "slug":     slug,
            "video_id": video_id,
            "videos":   _scan_videos(),
        })
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Upload complete — video ID: {video_id}"})
        return True
    except Exception as exc:
        try:
            (video_dir / "last_upload_error.txt").write_text(str(exc), encoding="utf-8")
        except Exception:
            pass
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Manual upload failed for {slug}: {exc}"})
        return False
    finally:
        await _task_end(f"upload:{slug}")


def _blocking_upload(
    video_path: Path, thumb_path: Path,
    seo: dict, publish_at: Any, output_dir: Path, approved: bool = False,
) -> str:
    from upload import upload_video
    return upload_video(video_path, thumb_path, seo, publish_at, output_dir, approved=approved)


@app.get("/api/youtube/analytics")
async def get_youtube_analytics() -> JSONResponse:
    global _cached_analytics
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"connected": False, "reason": "no_token"})
    try:
        data = await asyncio.to_thread(_fetch_full_analytics)
        _cached_analytics = {"connected": True, **data}
        asyncio.create_task(_agent_learn_task())
        asyncio.create_task(asyncio.to_thread(_run_goal_check))
        return JSONResponse(_cached_analytics)
    except Exception as exc:
        return JSONResponse({"connected": False, "reason": str(exc)})


@app.post("/api/sync-all")
async def sync_all() -> JSONResponse:
    """
    Full sync in one shot:
      1. Fetch YouTube Analytics (OAuth) → populate _cached_analytics
      2. Run goal check with real stats (watch hours, subs, views)
      3. Run agent learn (YouTube Data API) → sync per-video stats
    Returns combined result so the dashboard can update everything at once.
    """
    global _cached_analytics
    result: dict = {
        "analytics_ok":     False,
        "goals_updated":    0,
        "goals_completed":  0,
        "videos_learned":   0,
        "errors":           [],
    }

    await _broadcast({"type": "log", "level": "INFO",
                      "text": "🔄 Sync All: fetching real YouTube data…"})

    # ── 1. YouTube Analytics ─────────────────────────────────────────────────
    if YOUTUBE_TOKEN_FILE.exists():
        try:
            data = await asyncio.to_thread(_fetch_full_analytics)
            _cached_analytics = {"connected": True, **data}
            result["analytics_ok"] = True
            await _broadcast({"type": "log", "level": "INFO",
                              "text": "✅ Analytics: fetched channel + video stats"})
        except Exception as exc:
            result["errors"].append(f"analytics: {exc}")
            await _broadcast({"type": "log", "level": "WARN",
                              "text": f"⚠ Analytics failed: {exc}"})
    else:
        result["errors"].append("analytics: no YouTube token")

    # ── 2. Goal check with real stats ────────────────────────────────────────
    try:
        newly = await asyncio.to_thread(_run_goal_check)
        gs    = _goals.get_summary()
        result["goals_updated"]   = gs["total"]
        result["goals_completed"] = len(newly)
        await _broadcast({"type": "goals_update", "goals": gs})
        if newly:
            await _broadcast({"type": "log", "level": "INFO",
                              "text": f"🎯 {len(newly)} goal(s) completed!"})
    except Exception as exc:
        result["errors"].append(f"goals: {exc}")

    # ── 3. Agent learn from YouTube Data API ─────────────────────────────────
    try:
        from config import YOUTUBE_API_KEY as _yk
        if _yk:
            from googleapiclient.discovery import build
            vids     = _scan_videos()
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
                cfg = _agent_settings_load()
                cfg["last_learn_at"] = _dt.datetime.utcnow().isoformat()
                cfg["next_learn_at"] = (
                    _dt.datetime.utcnow() +
                    _dt.timedelta(hours=cfg.get("interval_hours", 6))
                ).isoformat()
                cfg["last_learn_count"] = count
                _agent_settings_save(cfg)

                ins  = _agent.get_insights()
                recs = _agent.get_recommendations()
                await _broadcast({"type": "agent_updated",
                                  "insights": ins, "recommendations": recs,
                                  "memory_size": len(_agent.get_all().get("videos", {}))})
                await _broadcast({
                    "type": "agent_status",
                    "last_learn_at":  cfg["last_learn_at"],
                    "next_learn_at":  cfg["next_learn_at"],
                    "interval_hours": cfg.get("interval_hours", 6),
                    "auto_learn":     cfg.get("auto_learn", True),
                })
                await _broadcast({"type": "log", "level": "INFO",
                                  "text": f"🤖 Agent: learned from {count} real YouTube videos"})
    except Exception as exc:
        result["errors"].append(f"agent_learn: {exc}")
        await _broadcast({"type": "log", "level": "WARN",
                          "text": f"⚠ Agent learn: {exc}"})

    result["goals"]  = _goals.get_summary()
    result["agent"]  = {
        "insights":        _agent.get_insights(),
        "top_topics":      _agent.get_top_topics(10),
        "recommendations": _agent.get_recommendations(5),
        "memory_size":     len(_agent.get_all().get("videos", {})),
        **_agent_settings_load(),
    }

    await _broadcast({"type": "log", "level": "INFO",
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


@app.get("/api/settings")
async def get_settings() -> JSONResponse:
    import channel_settings
    return JSONResponse(channel_settings.load())


@app.post("/api/settings")
async def save_settings_endpoint(request: Request) -> JSONResponse:
    import channel_settings
    data = await request.json()
    channel_settings.save(data)
    await _broadcast({"type": "settings_saved", "settings": channel_settings.load()})
    return JSONResponse({"status": "saved"})


@app.get("/api/auto-reply/stats")
async def get_auto_reply_stats() -> JSONResponse:
    stats: dict[str, int] = {}
    if OUTPUT_DIR.exists():
        for d in OUTPUT_DIR.iterdir():
            if not d.is_dir():
                continue
            rf = d / "replied_comments.json"
            if rf.exists():
                try:
                    replied = json.loads(rf.read_text(encoding="utf-8"))
                    stats[d.name] = len(replied) if isinstance(replied, list) else 0
                except Exception:
                    stats[d.name] = 0
    return JSONResponse({"stats": stats})


@app.get("/api/analytics/per-video")
async def get_per_video_analytics() -> JSONResponse:
    """
    Fetch view/like/comment counts for all uploaded videos using
    YouTube Data API v3 (no Analytics API needed — just YOUTUBE_API_KEY).
    """
    vids = _scan_videos()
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
        logger.warning(f"per-video analytics failed: {exc}")
        return JSONResponse({"videos": [], "error": str(exc)})


def _parse_iso_duration(dur: str) -> int:
    """Convert ISO 8601 duration (PT4M13S) to total seconds."""
    import re as _re
    m = _re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur)
    if not m:
        return 0
    h, mn, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mn * 60 + s


@app.post("/api/drive-backup/{slug}")
async def drive_backup_one(slug: str) -> JSONResponse:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "Video not found"}, status_code=404)
    if not (video_dir / "video.mp4").exists():
        return JSONResponse({"error": "video.mp4 not assembled yet"}, status_code=400)
    if (video_dir / "drive_id.txt").exists():
        fid = (video_dir / "drive_id.txt").read_text(encoding="utf-8").strip()
        return JSONResponse({"status": "already_backed_up", "drive_id": fid})
    asyncio.create_task(_drive_backup_task(slug, video_dir))
    return JSONResponse({"status": "started"})


@app.post("/api/drive-backup-all")
async def drive_backup_all_route() -> JSONResponse:
    pending = [
        d.name for d in OUTPUT_DIR.iterdir()
        if d.is_dir() and (d / "video.mp4").exists() and not (d / "drive_id.txt").exists()
    ]
    if not pending:
        return JSONResponse({"status": "nothing_to_backup"})
    asyncio.create_task(_drive_backup_all_task(pending))
    return JSONResponse({"status": "started", "count": len(pending)})


async def _drive_backup_task(slug: str, video_dir: Path) -> None:
    try:
        import json as _json
        title = slug.replace("_", " ")
        seo_path = video_dir / "seo.json"
        if seo_path.exists():
            try:
                title = _json.loads(seo_path.read_text(encoding="utf-8")).get("title", title)
            except Exception:
                pass
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Drive backup starting: {title[:55]}"})
        from gdrive import upload_to_drive
        file_id = await asyncio.to_thread(upload_to_drive, video_dir / "video.mp4", title, video_dir)
        await _broadcast({"type": "drive_backup_complete", "slug": slug, "drive_id": file_id})
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Drive backup complete — ID: {file_id}"})
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Drive backup failed ({slug}): {exc}"})


async def _drive_backup_all_task(slugs: list[str]) -> None:
    for slug in slugs:
        await _drive_backup_task(slug, OUTPUT_DIR / slug)


@app.post("/api/auto-reply/{slug}")
async def auto_reply(slug: str) -> JSONResponse:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "Video not found"}, status_code=404)
    uploaded = video_dir / "uploaded.txt"
    if not uploaded.exists():
        return JSONResponse({"error": "Video not uploaded yet"}, status_code=400)
    video_id = uploaded.read_text(encoding="utf-8").strip()
    asyncio.create_task(_auto_reply_task(slug, video_id, video_dir))
    return JSONResponse({"status": "started", "video_id": video_id})


async def _auto_reply_task(slug: str, video_id: str, video_dir: Path) -> None:
    try:
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Auto-reply: fetching comments for {slug}…"})
        count = await asyncio.to_thread(_blocking_auto_reply, video_id, video_dir)
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Auto-reply: posted {count} replies"})
        await _broadcast({"type": "auto_reply_done", "slug": slug, "count": count})
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Auto-reply failed ({slug}): {exc}"})


def _blocking_auto_reply(video_id: str, video_dir: Path) -> int:
    from auto_reply import reply_to_comments
    return reply_to_comments(video_id, video_dir)


@app.post("/api/upload-short/{slug}")
async def upload_short_endpoint(slug: str) -> JSONResponse:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    short_path = video_dir / "short" / "video.mp4"
    if not short_path.exists():
        return JSONResponse({"error": "Short video not found — generate it first"}, status_code=404)
    asyncio.create_task(_upload_short_task(slug, video_dir))
    return JSONResponse({"status": "started"})


async def _upload_short_task(slug: str, video_dir: Path) -> None:
    try:
        keyword = slug.replace("_", " ")
        if (video_dir / "seo.json").exists():
            import json as _json
            keyword = _json.loads((video_dir / "seo.json").read_text("utf-8")).get("title", keyword)[:60]
        short_path = video_dir / "short" / "video.mp4"
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Uploading short for '{keyword[:50]}'…"})
        from shorts import upload_short
        video_id = await asyncio.to_thread(upload_short, short_path, keyword, video_dir)
        await _broadcast({"type": "short_done", "slug": slug, "video_id": video_id,
                          "url": f"https://youtube.com/shorts/{video_id}"})
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Short uploaded → https://youtube.com/shorts/{video_id}"})
        try:
            from telegram_bot import notify_short_complete
            await asyncio.to_thread(notify_short_complete, keyword, video_id)
        except Exception:
            pass
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Short upload failed ({slug}): {exc}"})


@app.post("/api/make-short/{slug}")
async def make_short(slug: str) -> JSONResponse:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "Video not found"}, status_code=404)
    asyncio.create_task(_short_task(slug, video_dir))
    return JSONResponse({"status": "started"})


async def _short_task(slug: str, video_dir: Path) -> None:
    await _task_start(f"short:{slug}", "short", slug, f"Generating Short: {slug.replace('_',' ')}")
    try:
        keyword = slug.replace("_", " ")
        if (video_dir / "seo.json").exists():
            import json as _json
            keyword = _json.loads((video_dir / "seo.json").read_text("utf-8")).get("title", keyword)[:60]
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Shorts: generating for '{keyword[:50]}'…"})
        from shorts import generate_short, upload_short
        short_path = await asyncio.to_thread(generate_short, keyword, video_dir)
        video_id   = await asyncio.to_thread(upload_short, short_path, keyword, video_dir)
        await _broadcast({"type": "short_done", "slug": slug, "video_id": video_id,
                          "url": f"https://youtube.com/shorts/{video_id}"})
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Short uploaded → https://youtube.com/shorts/{video_id}"})
        # Telegram notification
        try:
            from telegram_bot import notify_short_complete
            await asyncio.to_thread(notify_short_complete, keyword, video_id)
        except Exception:
            pass
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Short failed ({slug}): {exc}"})
    finally:
        await _task_end(f"short:{slug}")


@app.get("/api/sheets/url")
async def sheets_url() -> JSONResponse:
    try:
        from sheets import get_sheet_url
        url = get_sheet_url()
        return JSONResponse({"url": url})
    except Exception as exc:
        return JSONResponse({"url": "", "error": str(exc)})


@app.post("/api/sheets/sync/{slug}")
async def sheets_sync(slug: str) -> JSONResponse:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    asyncio.create_task(_sheets_sync_task(slug, video_dir))
    return JSONResponse({"status": "started"})


async def _sheets_sync_task(slug: str, video_dir: Path) -> None:
    try:
        keyword = slug.replace("_", " ")
        from sheets import sync_video
        url = await asyncio.to_thread(sync_video, keyword, video_dir)
        await _broadcast({"type": "sheets_sync_done", "slug": slug, "url": url})
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Sheets synced for {slug}: {url}"})
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Sheets sync failed ({slug}): {exc}"})


@app.post("/api/sheets/sync-all")
async def sheets_sync_all() -> JSONResponse:
    asyncio.create_task(_sheets_sync_all_task())
    return JSONResponse({"status": "started"})


async def _sheets_sync_all_task() -> None:
    from sheets import sync_video
    from config import OUTPUT_DIR as _od
    count = 0
    for d in sorted(_od.iterdir()):
        if d.is_dir() and (d / "seo.json").exists():
            try:
                await asyncio.to_thread(sync_video, d.name.replace("_", " "), d)
                count += 1
            except Exception as exc:
                logger.warning(f"Sheets sync failed for {d.name}: {exc}")
    await _broadcast({"type": "log", "level": "INFO",
                      "text": f"Sheets: synced {count} videos"})


@app.post("/api/telegram/test")
async def telegram_test() -> JSONResponse:
    try:
        from telegram_bot import test_connection
        ok = await asyncio.to_thread(test_connection)
        return JSONResponse({"ok": ok})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)})


@app.get("/api/optimizer/ranks/all")
async def optimizer_ranks() -> JSONResponse:
    try:
        from channel_optimizer import get_all_ranks
        return JSONResponse(get_all_ranks())
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


@app.get("/api/optimizer/{slug}")
async def optimizer_audit(slug: str) -> JSONResponse:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        from channel_optimizer import run_full_audit
        uploaded_p = video_dir / "uploaded.txt"
        video_id   = uploaded_p.read_text(encoding="utf-8").strip() if uploaded_p.exists() else None
        keyword    = slug.replace("_", " ")
        result     = await asyncio.to_thread(run_full_audit, video_dir, keyword, video_id)
        return JSONResponse(result)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


_SCHEDULE_FILE = BASE / "schedule.json"

@app.get("/api/schedule")
async def get_schedule() -> JSONResponse:
    if _SCHEDULE_FILE.exists():
        return JSONResponse(json.loads(_SCHEDULE_FILE.read_text(encoding="utf-8")))
    return JSONResponse({"time": "09:00", "count": 1, "enabled": False})

@app.post("/api/schedule")
async def save_schedule(request: Request) -> JSONResponse:
    data = await request.json()
    _atomic_write_text(_SCHEDULE_FILE, json.dumps(data, indent=2))
    return JSONResponse({"status": "saved"})


@app.post("/api/run")
async def start_run(count: int = 1, dry_run: bool = False) -> JSONResponse:
    global _running
    if _running:
        return JSONResponse({"error": "Pipeline already running"}, status_code=409)
    import runcontrol
    holder = runcontrol.lock_holder()
    if holder:
        return JSONResponse({"error": f"Pipeline already running in another process (PID {holder})"},
                            status_code=409)
    count = max(1, min(int(count), 5))
    _running = True
    asyncio.create_task(_pipeline_task(count, dry_run))
    return JSONResponse({"status": "started", "count": count, "dry_run": dry_run})


# ── WebSocket ──────────────────────────────────────────────────────────────────

@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    _ws_clients.append(ws)
    try:
        # Send current state immediately on connect
        channel: dict = {}
        if YOUTUBE_TOKEN_FILE.exists():
            try:
                channel = await asyncio.to_thread(_fetch_channel_info)
            except Exception:
                pass
        stype = _secrets_type()
        await ws.send_json({
            "type":          "init",
            "running":       _running,
            "videos":        _scan_videos(),
            "token_ok":      YOUTUBE_TOKEN_FILE.exists(),
            "secrets_ok":    stype == "installed",
            "secrets_type":  stype,
            "oauth_running": _oauth_running,
            "channel":       channel or None,
        })
        # Keep connection alive; ignore any client messages
        while True:
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=25.0)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "ping"})
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        if ws in _ws_clients:
            _ws_clients.remove(ws)


# ── Pipeline subprocess ────────────────────────────────────────────────────────

async def _pipeline_task(count: int, dry_run: bool) -> None:
    global _running, _stop_requested, _current_keyword
    _stop_requested = False
    _current_keyword = ""
    try:
        cmd = [sys.executable, "-u", str(BASE / "master.py"), "--count", str(count)]
        if dry_run:
            cmd.append("--dry-run")

        await _broadcast({"type": "pipeline_start", "count": count, "dry_run": dry_run})

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(BASE),
        )

        async for raw in proc.stdout:  # type: ignore[union-attr]
            text = raw.decode("utf-8", errors="replace").rstrip()
            if not text:
                continue
            level = (
                "ERROR"   if any(x in text for x in ("[ERROR]", "[CRITICAL]")) else
                "WARNING" if "[WARNING]" in text else
                "INFO"
            )
            await _broadcast({"type": "log", "level": level, "text": text})
            # Track current keyword server-side for Telegram /status
            kw_match = re.search(r"VIDEO \d+:\s+(.+)$", text)
            if kw_match:
                _current_keyword = kw_match.group(1).strip()
            # Stop is handled by master.py itself: it checks the STOP flag
            # file (written by /api/pipeline/stop) before each video and
            # exits cleanly after the one in progress.

        await proc.wait()
        _current_keyword = ""
        vids = _scan_videos()
        await _broadcast({
            "type":      "pipeline_end",
            "exit_code": proc.returncode,
            "videos":    vids,
        })
        # Auto-learn from newly uploaded videos after pipeline completes
        if proc.returncode == 0:
            asyncio.create_task(_agent_learn_task())

        # Daily Telegram summary after any completed run
        try:
            from telegram_bot import notify_daily_summary
            uploaded = sum(1 for v in vids if v.get("video_id"))
            assembled = sum(1 for v in vids if v.get("stages", {}).get("assemble"))
            ca = _cached_analytics.get("channel_analytics", {})
            await asyncio.to_thread(notify_daily_summary, {
                "assembled":   assembled,
                "uploaded":    uploaded,
                "views":       ca.get("views", 0),
                "subs":        _cached_analytics.get("channel", {}).get("subscribers", 0),
                "watch_hours": round(ca.get("estimatedMinutesWatched", 0) / 60, 1),
                "ypp_pct":     min(100.0, round(ca.get("estimatedMinutesWatched", 0) / 60 / 4000 * 100, 1)),
            })
        except Exception:
            pass
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR", "text": f"Dashboard error: {exc}"})
        await _broadcast({"type": "pipeline_end", "exit_code": -1, "videos": _scan_videos()})
    finally:
        _running = False
        _current_keyword = ""


# ── Pipeline stop ──────────────────────────────────────────────────────────────

@app.get("/api/logs")
async def get_logs() -> JSONResponse:
    """Return the last 300 lines of log.txt."""
    log_file = BASE / "log.txt"
    if not log_file.exists():
        return JSONResponse({"lines": []})
    try:
        from security import redact
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        # Older log lines may predate the RedactingFilter — mask on the way out too.
        return JSONResponse({"lines": [redact(l) for l in lines[-300:]]})
    except Exception as exc:
        return JSONResponse({"lines": [], "error": str(exc)})


@app.get("/api/logs/download")
async def download_logs():
    """Download the full log.txt file."""
    from fastapi.responses import FileResponse
    log_file = BASE / "log.txt"
    if not log_file.exists():
        return JSONResponse({"error": "No log file"}, status_code=404)
    from fastapi.responses import Response
    from security import redact
    text = redact(log_file.read_text(encoding="utf-8", errors="replace"))
    return Response(text, media_type="text/plain",
                    headers={"Content-Disposition": 'attachment; filename="ytauto.log"'})


@app.get("/api/videos/states")
async def video_states() -> JSONResponse:
    """Where every video is in the pipeline (db.VIDEO_STATES), newest first, with failure reasons."""
    import db as _db
    states = await asyncio.to_thread(_db.get_video_states)
    counts: dict[str, int] = {}
    for v in states:
        counts[v["state"]] = counts.get(v["state"], 0) + 1
    return JSONResponse({"videos": states, "counts": counts})


@app.get("/healthz")
async def healthz() -> JSONResponse:
    """Unauthenticated liveness probe (no details)."""
    return JSONResponse({"status": "ok"})


@app.get("/api/health")
async def health() -> JSONResponse:
    """
    Readiness/health summary: configuration problems, database, Anthropic
    account state, YouTube quota, disk space and pipeline status.
    status = "ok" | "degraded" (warnings / external service down) | "error".
    """
    import shutil as _sh
    from config import validate_config
    import cost_tracker as _ct
    import runcontrol
    import yt_quota

    problems = validate_config(for_pipeline=True)
    checks: dict[str, Any] = {
        "config": [{"level": l, "message": m} for l, m in problems],
    }
    try:
        import db as _db
        with _db.get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {exc}"
    checks["anthropic_credit_exhausted"] = _ct.is_anthropic_known_exhausted()
    checks["youtube_quota"] = yt_quota.summary()
    checks["disk_free_gb"] = round(_sh.disk_usage(str(BASE)).free / 1e9, 1)
    checks["pipeline_running"] = _running or bool(runcontrol.lock_holder())
    checks["budget"] = _ct.check_budget()

    status = "ok"
    if any(l == "warning" for l, _ in problems) or checks["anthropic_credit_exhausted"] \
            or checks["youtube_quota"]["exhausted"] or checks["disk_free_gb"] < 5 \
            or not checks["budget"]["within_budget"]:
        status = "degraded"
    if any(l == "error" for l, _ in problems) or checks["database"] != "ok":
        status = "error"
    return JSONResponse({"status": status, "checks": checks})


@app.get("/api/youtube/quota")
async def youtube_quota() -> JSONResponse:
    """Rough Data API units used today (Pacific day) and whether the quota is exhausted."""
    import yt_quota
    return JSONResponse(yt_quota.summary())


@app.get("/api/system/info")
async def system_info() -> JSONResponse:
    """Return system health info."""
    import platform
    import shutil
    disk = shutil.disk_usage(str(BASE))
    videos = _scan_videos()
    uploaded  = sum(1 for v in videos if v.get("video_id"))
    has_short = sum(1 for v in videos if v.get("has_short"))
    return JSONResponse({
        "platform":       platform.system(),
        "python_version": platform.python_version(),
        "disk_free_gb":   round(disk.free / 1e9, 1),
        "disk_used_gb":   round(disk.used / 1e9, 1),
        "disk_total_gb":  round(disk.total / 1e9, 1),
        "output_dir":     str(OUTPUT_DIR),
        "videos_total":   len(videos),
        "videos_uploaded": uploaded,
        "shorts_total":   has_short,
        "token_ok":       YOUTUBE_TOKEN_FILE.exists(),
        "secrets_ok":     _secrets_type() == "installed",
        "pipeline_running": _running,
        "youtube_quota":  __import__("yt_quota").summary(),
    })


@app.post("/api/pipeline/stop")
async def pipeline_stop() -> JSONResponse:
    global _stop_requested
    if not _running:
        return JSONResponse({"status": "not_running"})
    _stop_requested = True
    import runcontrol
    runcontrol.request_stop()
    await _broadcast({"type": "log", "level": "WARNING",
                      "text": "⛔ Stop requested — will halt after current video."})
    return JSONResponse({"status": "stop_requested"})


# ── Built-in scheduler ────────────────────────────────────────────────────────

_SCHEDULER_STATE = BASE / "data" / "scheduler_state.json"
_SCHEDULER_CATCHUP_MINUTES = 120


async def _scheduler_loop() -> None:
    """
    Background loop: reads schedule.json every 30 s and fires the pipeline
    once per day at/after the configured time.

    The old loop fired only when the clock read exactly HH:MM during a 60 s
    sleep cycle, so drift or a busy event loop could skip the minute, and a
    run already in progress at that minute skipped the whole day. Now it
    fires at any point in a catch-up window after HH:MM (waiting for a busy
    pipeline to finish), and the last fired date is stored on disk so a
    dashboard restart can't fire twice the same day. master.py's run lock
    prevents overlap with scheduler.py / run.bat.
    """
    global _running
    import datetime as _dt
    from jsonio import read_json, atomic_write_json

    while True:
        try:
            await asyncio.sleep(30)
            sf = BASE / "schedule.json"
            if not sf.exists():
                continue
            try:
                cfg = json.loads(sf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not cfg.get("enabled", False):
                continue

            sched_time = cfg.get("time", "09:00")  # "HH:MM"
            try:
                hh, mm = (int(x) for x in sched_time.split(":"))
            except Exception:
                continue
            now = _dt.datetime.now()
            due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            today = now.strftime("%Y-%m-%d")
            state = read_json(_SCHEDULER_STATE, default={}) or {}
            if state.get("last_fired_date") == today:
                continue
            if not (due <= now <= due + _dt.timedelta(minutes=_SCHEDULER_CATCHUP_MINUTES)):
                continue
            if _running:
                continue   # try again on the next tick — still inside the window

            atomic_write_json(_SCHEDULER_STATE, {"last_fired_date": today, "fired_at": now.isoformat()})
            count = int(cfg.get("count", 1))
            logger.info(f"Scheduler: firing pipeline count={count} (scheduled {sched_time})")
            await _broadcast({"type": "log", "level": "INFO",
                              "text": f"⏰ Scheduler: auto-starting pipeline ({count} video(s))"})
            _running = True
            # master.py sends the Telegram "pipeline started" message itself.
            asyncio.create_task(_pipeline_task(count, False))

        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug(f"Scheduler loop error: {exc}")


# ── Bulk operations ────────────────────────────────────────────────────────────

def _bulk_upload_candidates() -> list[str]:
    """
    Videos that are allowed to go out without another human decision:
    assembled, SEO done, not uploaded, not rejected, not held for review,
    and either passed the Quality Gate or were explicitly approved.
    Dry-run / never-gated videos are NOT included — they belong in the
    review queue.
    """
    import db as _db
    out: list[str] = []
    for v in _scan_videos():
        slug = v["slug"]
        d = OUTPUT_DIR / slug
        if not (d / "video.mp4").exists() or not (d / "seo.json").exists():
            continue
        if (d / "uploaded.txt").exists() or (d / "rejected.json").exists() \
                or (d / "held_for_review.json").exists():
            continue
        approved = (d / "approved_for_review.json").exists()
        gate_ok = bool((_db.get_video(slug) or {}).get("gate_passed"))
        if approved or gate_ok:
            out.append(slug)
    return out


@app.post("/api/bulk/upload-all")
async def bulk_upload_all() -> JSONResponse:
    """Upload every gate-passed/approved video, one at a time; the publish guard spreads them across days."""
    pending = _bulk_upload_candidates()
    if not pending:
        return JSONResponse({"status": "nothing_to_upload", "count": 0})

    async def _run_sequentially() -> None:
        for slug in pending:
            await _manual_upload_task(slug, OUTPUT_DIR / slug,
                                      approved=(OUTPUT_DIR / slug / "approved_for_review.json").exists())

    asyncio.create_task(_run_sequentially())
    return JSONResponse({"status": "started", "count": len(pending), "slugs": pending})


@app.post("/api/bulk/short-all")
async def bulk_short_all() -> JSONResponse:
    """Generate a Short for every video that doesn't have one yet."""
    pending = [v for v in _scan_videos()
               if v.get("stages", {}).get("assemble") and not v.get("has_short")]
    if not pending:
        return JSONResponse({"status": "nothing_to_do", "count": 0})
    for v in pending:
        asyncio.create_task(_short_task(v["slug"], OUTPUT_DIR / v["slug"]))
    return JSONResponse({"status": "started", "count": len(pending),
                         "slugs": [v["slug"] for v in pending]})


@app.post("/api/bulk/reply-all")
async def bulk_reply_all() -> JSONResponse:
    """Auto-reply to comments on every uploaded video."""
    uploaded = [v for v in _scan_videos() if v.get("video_id")]
    if not uploaded:
        return JSONResponse({"status": "nothing_to_do", "count": 0})
    for v in uploaded:
        asyncio.create_task(_auto_reply_task(v["slug"], v["video_id"], OUTPUT_DIR / v["slug"]))
    return JSONResponse({"status": "started", "count": len(uploaded)})


@app.get("/api/video/{slug}/detail")
async def video_detail(slug: str) -> JSONResponse:
    """Return full metadata for a single video: SEO, script preview, stats."""
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "not found"}, status_code=404)

    detail: dict[str, Any] = {"slug": slug, "keyword": slug.replace("_", " ")}

    # SEO
    seo_path = video_dir / "seo.json"
    if seo_path.exists():
        try:
            detail["seo"] = json.loads(seo_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    # Script preview (first 600 chars)
    script_path = video_dir / "script.txt"
    if script_path.exists():
        try:
            full = script_path.read_text(encoding="utf-8")
            detail["script_preview"] = full[:800]
            detail["script_words"]   = len(full.split())
        except Exception:
            pass

    # Short script preview
    short_script = video_dir / "short" / "script.txt"
    if short_script.exists():
        try:
            detail["short_script_preview"] = short_script.read_text(encoding="utf-8")[:400]
        except Exception:
            pass

    # File sizes
    for fname, key in [("video.mp4", "video_mb"), ("voice.mp3", "voice_mb"),
                        ("thumbnail.jpg", "thumbnail_kb")]:
        p = video_dir / fname
        if p.exists():
            size = p.stat().st_size
            detail[key] = round(size / (1024 * 1024 if fname.endswith(".mp4") else 1024), 1)

    # Rank history
    hist = video_dir / "rank_history.json"
    if hist.exists():
        try:
            detail["rank_history"] = json.loads(hist.read_text(encoding="utf-8"))[-7:]
        except Exception:
            pass

    # Upload info
    if (video_dir / "uploaded.txt").exists():
        detail["video_id"] = (video_dir / "uploaded.txt").read_text(encoding="utf-8").strip()
    if (video_dir / "short" / "uploaded.txt").exists():
        detail["short_video_id"] = (video_dir / "short" / "uploaded.txt").read_text(encoding="utf-8").strip()

    return JSONResponse(detail)


# ── Keyword queue ─────────────────────────────────────────────────────────────

@app.get("/api/keywords/queue")
async def get_keyword_queue() -> JSONResponse:
    from keywords_queue import load_queue
    return JSONResponse({"queue": load_queue()})


@app.post("/api/keywords/queue")
async def add_to_keyword_queue(req: Request) -> JSONResponse:
    from keywords_queue import add_keywords, load_queue
    body = await req.json()
    keywords = body.get("keywords") or ([body["keyword"]] if body.get("keyword") else [])
    keywords = [k.strip() for k in keywords if k.strip()]
    if not keywords:
        return JSONResponse({"error": "no keywords provided"}, status_code=400)
    added = add_keywords(keywords, added_by="user")
    q = load_queue()
    await _broadcast({"type": "queue_update", "queue": q})
    return JSONResponse({"added": added, "queue": q})


@app.delete("/api/keywords/queue/{keyword}")
async def remove_from_keyword_queue(keyword: str) -> JSONResponse:
    from urllib.parse import unquote
    from keywords_queue import remove_keyword, load_queue
    removed = remove_keyword(unquote(keyword))
    q = load_queue()
    await _broadcast({"type": "queue_update", "queue": q})
    return JSONResponse({"removed": removed, "queue": q})


@app.post("/api/keywords/research")
async def trigger_keyword_research() -> JSONResponse:
    asyncio.create_task(_research_task())
    return JSONResponse({"status": "started"})


@app.get("/api/research/preview")
async def research_preview() -> JSONResponse:
    """Return a fresh set of keyword ideas without adding them to the queue."""
    try:
        from research import get_trending_keywords
        keywords = await asyncio.to_thread(get_trending_keywords, 10)
        # Don't mark as used — this is just a preview
        return JSONResponse({"keywords": keywords, "count": len(keywords)})
    except Exception as exc:
        return JSONResponse({"error": str(exc), "keywords": []}, status_code=500)


@app.get("/api/research/used")
async def get_used_keywords() -> JSONResponse:
    """Return the rolling used-keyword log."""
    try:
        from research import _load_used
        used = _load_used()
        return JSONResponse({"count": len(used), "used": used})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def _research_task() -> None:
    await _task_start("research", "research", "", "Running keyword research…")
    await _broadcast({"type": "log", "level": "INFO",
                      "text": "🔍 Keyword research starting — fetching trends…"})
    try:
        from research import get_trending_keywords
        from keywords_queue import add_keywords, load_queue
        keywords = await asyncio.to_thread(get_trending_keywords, 10)
        added = add_keywords(keywords, added_by="research")
        q = load_queue()
        await _broadcast({"type": "queue_update", "queue": q})
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"🔍 Research done — {added} new keyword(s) added to queue"})
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Keyword research failed: {exc}"})
    finally:
        await _task_end("research")


@app.get("/api/tasks")
async def get_active_tasks() -> JSONResponse:
    return JSONResponse({"tasks": list(_active_tasks.values())})


# ── Thumbnail regeneration ─────────────────────────────────────────────────────

@app.post("/api/regen/thumbnail/{slug}")
async def regen_thumbnail(slug: str) -> JSONResponse:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    if not (video_dir / "seo.json").exists():
        return JSONResponse({"error": "no seo.json — run pipeline first"}, status_code=400)
    asyncio.create_task(_regen_thumbnail_task(slug, video_dir))
    return JSONResponse({"status": "started"})


async def _regen_thumbnail_task(slug: str, video_dir: Path) -> None:
    await _task_start(f"thumb:{slug}", "thumbnail", slug, f"Regenerating thumbnail: {slug.replace('_', ' ')}")
    await _broadcast({"type": "log", "level": "INFO",
                      "text": f"Thumbnail regen: starting for {slug}…"})
    try:
        # Remove existing thumbnail so the generator runs fresh
        old_thumb = video_dir / "thumbnail.jpg"
        if old_thumb.exists():
            old_thumb.unlink()

        seo_data = json.loads((video_dir / "seo.json").read_text(encoding="utf-8"))
        keyword  = seo_data.get("title", slug.replace("_", " "))

        from thumbnail import create_thumbnail
        await asyncio.to_thread(create_thumbnail, keyword, video_dir)

        await _broadcast({"type": "thumbnail_done", "slug": slug})
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"Thumbnail regenerated for {slug}"})
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Thumbnail regen failed ({slug}): {exc}"})
    finally:
        await _task_end(f"thumb:{slug}")


# ── View-milestone tracker ────────────────────────────────────────────────────

_MILESTONES   = [100, 500, 1000, 5000, 10000, 50000, 100_000]
_MILESTONE_FILE = BASE / "milestones.json"

# ── Goal + Agent memory init ──────────────────────────────────────────────────
import goals as _goals
import agent_memory as _agent
_goals.seed_default_goals()   # creates starter goals on first launch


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
                    logger.info(f"Post-publish: engagement comment posted on {n} newly public video(s)")
            except Exception as exc:
                logger.debug(f"Post-publish tasks error: {exc}")
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug(f"Milestone checker error: {exc}")


def _check_milestones_sync() -> None:
    from config import YOUTUBE_API_KEY
    if not YOUTUBE_API_KEY:
        return

    import state_store
    history: dict[str, list[int]] = state_store.load("milestones", {}, legacy=_MILESTONE_FILE)

    vids = _scan_videos()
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
                            logger.info(f"Milestone: '{title}' hit {m:,} views")
                        except Exception:
                            pass

        state_store.save("milestones", history)
    except Exception as exc:
        logger.debug(f"Milestone check failed: {exc}")


@app.post("/api/milestones/check")
async def trigger_milestone_check() -> JSONResponse:
    """Manually trigger a milestone check."""
    asyncio.create_task(asyncio.to_thread(_check_milestones_sync))
    return JSONResponse({"status": "started"})


@app.get("/api/milestones")
async def get_milestones() -> JSONResponse:
    import state_store
    history = state_store.load("milestones", {}, legacy=_MILESTONE_FILE)
    return JSONResponse({"milestones": history})


# ── API Cost tracking ─────────────────────────────────────────────────────────

@app.get("/api/costs")
async def get_costs() -> JSONResponse:
    import cost_tracker
    return JSONResponse(cost_tracker.get_summary())


@app.get("/api/costs/history")
async def get_costs_history() -> JSONResponse:
    import cost_tracker
    return JSONResponse({"history": cost_tracker.get_all()})


@app.get("/api/costs/per-video")
async def get_costs_per_video() -> JSONResponse:
    import cost_tracker
    return JSONResponse({"videos": cost_tracker.get_per_video()})


@app.get("/api/costs/daily")
async def get_costs_daily(days: int = 30) -> JSONResponse:
    import cost_tracker
    return JSONResponse({"daily": cost_tracker.get_daily_totals(days)})


@app.post("/api/costs/backfill")
async def backfill_costs() -> JSONResponse:
    """Estimate and insert cost entries for existing videos that have no log yet."""
    import cost_tracker
    from config import CLAUDE_MODEL
    inserted = await asyncio.to_thread(
        cost_tracker.backfill_from_outputs, OUTPUT_DIR, CLAUDE_MODEL
    )
    summary = cost_tracker.get_summary()
    return JSONResponse({"inserted": inserted, "summary": summary})


@app.post("/api/costs/budget")
async def set_costs_budget(request: Request) -> JSONResponse:
    import channel_settings as _cs
    body = await request.json()
    budget = float(body.get("monthly_budget_usd", 50))
    settings = _cs.load()
    settings["monthly_budget_usd"] = budget
    _cs.save(settings)
    return JSONResponse({"status": "saved", "monthly_budget_usd": budget})


# ── CSV export ────────────────────────────────────────────────────────────────

@app.get("/api/analytics/export.csv")
async def export_analytics_csv():
    from fastapi.responses import StreamingResponse
    import io, csv as _csv
    vids = _scan_videos()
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


# ── Goal system endpoints ─────────────────────────────────────────────────────

@app.get("/api/goals")
async def get_goals() -> JSONResponse:
    return JSONResponse(_goals.get_summary())


@app.post("/api/goals")
async def create_goal_endpoint(request: Request) -> JSONResponse:
    body = await request.json()
    try:
        g = _goals.create_goal(
            goal_type=body["type"],
            target=float(body["target"]),
            title=body.get("title", ""),
            deadline=body.get("deadline", ""),
            notes=body.get("notes", ""),
        )
        await _broadcast({"type": "goals_update", "goals": _goals.get_summary()})
        return JSONResponse(g)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.delete("/api/goals/{goal_id}")
async def delete_goal_endpoint(goal_id: str) -> JSONResponse:
    ok = _goals.delete_goal(goal_id)
    await _broadcast({"type": "goals_update", "goals": _goals.get_summary()})
    return JSONResponse({"deleted": ok})


@app.patch("/api/goals/{goal_id}")
async def update_goal_endpoint(goal_id: str, request: Request) -> JSONResponse:
    body = await request.json()
    g = _goals.update_goal(goal_id, **body)
    if not g:
        return JSONResponse({"error": "not found"}, status_code=404)
    await _broadcast({"type": "goals_update", "goals": _goals.get_summary()})
    return JSONResponse(g)


@app.post("/api/goals/analyze")
async def analyze_channel_goals() -> JSONResponse:
    """Agent analyzes channel state and auto-creates smart personalized goals."""
    stats = _build_goal_stats()
    ins   = _agent.get_insights()
    result = await asyncio.to_thread(_goals.analyze_and_generate_goals, stats, ins)
    await _broadcast({"type": "goals_update", "goals": _goals.get_summary()})
    return JSONResponse(result)


@app.post("/api/goals/check")
async def trigger_goal_check() -> JSONResponse:
    newly = await asyncio.to_thread(_run_goal_check)
    return JSONResponse({"newly_completed": len(newly), "goals": _goals.get_summary()})


def _build_goal_stats() -> dict:
    """Collect current channel stats into the unified stats dict used by goal system."""
    stats: dict = {}
    try:
        vids = _scan_videos()
        stats["upload_count"]    = sum(1 for v in vids if v.get("video_id"))
        stats["monthly_uploads"] = _count_monthly_uploads(vids)
    except Exception:
        pass
    try:
        import cost_tracker as _ct
        cs = _ct.get_summary()
        stats["monthly_api_cost"] = cs.get("this_month_cost_usd", 0)
    except Exception:
        pass
    if _cached_analytics:
        ca  = _cached_analytics.get("channel_analytics", {})
        ch  = _cached_analytics.get("channel", {})
        sum_data = _cached_analytics.get("summary", {})
        stats["subscribers"]   = ch.get("subscribers", 0)
        stats["total_views"]   = ch.get("total_views", 0)
        stats["watch_hours"]   = round(ca.get("estimatedMinutesWatched", 0) / 60, 1)
        stats["monthly_views"] = int(ca.get("views", 0))
        stats["ctr"]           = float(ca.get("impressionClickThroughRate", 0) or 0) / 100
        # YPP percent (worst of the two criteria)
        sub_pct = min(100, stats["subscribers"] / 10)   # /1000 * 100 simplified
        wh_pct  = min(100, stats["watch_hours"] / 40)   # /4000 * 100 simplified
        stats["ypp_pct"] = round(min(sub_pct, wh_pct), 1)
    try:
        pvdata = _cached_analytics.get("videos", [])
        stats["total_likes"]    = sum(int(v.get("likes", 0)) for v in pvdata)
        stats["total_comments"] = sum(int(v.get("comments", 0)) for v in pvdata)
        if pvdata:
            total_v = sum(int(v.get("views", 0)) for v in pvdata)
            stats["avg_views_per_video"] = total_v // len(pvdata)
    except Exception:
        pass
    return stats


def _run_goal_check() -> list[dict]:
    """Collect current stats and run goal completion check."""
    stats = _build_goal_stats()
    newly = _goals.check_all_goals(stats)
    for g in newly:
        try:
            from telegram_bot import notify_goal_complete
            notify_goal_complete(g["title"], g["target"], g["unit"])
        except Exception:
            pass
        asyncio.get_event_loop().call_soon_threadsafe(
            asyncio.ensure_future,
            _broadcast({"type": "goal_completed", "goal": g, "goals": _goals.get_summary()})
        )
    return newly


def _count_monthly_uploads(vids: list) -> int:
    import datetime as _dt
    month = _dt.datetime.now().strftime("%Y-%m")
    return sum(1 for v in vids if (v.get("upload_date") or "").startswith(month))


async def _goal_checker_loop() -> None:
    """
    Check goals every hour.
    Every 4th run (~4 hours) also re-fetch YouTube Analytics so watch_hours
    and subscriber counts are always real, not stale.
    """
    global _cached_analytics
    _run_count = 0
    while True:
        try:
            await asyncio.sleep(3600)
            _run_count += 1
            # Refresh analytics every 4 runs so goal stats are accurate
            if _run_count % 4 == 0 and YOUTUBE_TOKEN_FILE.exists():
                try:
                    data = await asyncio.to_thread(_fetch_full_analytics)
                    _cached_analytics = {"connected": True, **data}
                    logger.info("Goal checker: refreshed analytics")
                except Exception as exc:
                    logger.debug(f"Goal checker analytics refresh: {exc}")
            await asyncio.to_thread(_run_goal_check)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug(f"Goal checker error: {exc}")


# ── Agent auto-learn settings + loop ─────────────────────────────────────────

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
            logger.info("Agent auto-learn: starting scheduled learn cycle")
            await _broadcast({"type": "log", "level": "INFO",
                              "text": "🤖 Agent: auto-learn cycle starting…"})
            await _agent_learn_task()

            # Optionally run smart goal analysis after learning
            cfg = _agent_settings_load()   # reload in case changed
            if cfg.get("auto_analyze_goals", True):
                stats = _build_goal_stats()
                ins   = _agent.get_insights()
                result = await asyncio.to_thread(_goals.analyze_and_generate_goals, stats, ins)
                new_count = len(result.get("created", []))
                if new_count:
                    await _broadcast({"type": "goals_update",
                                      "goals": _goals.get_summary()})
                    await _broadcast({
                        "type": "log", "level": "INFO",
                        "text": f"🎯 Agent: created {new_count} new goal(s) from analysis",
                    })

            # Record last-run time and schedule next
            now_iso = _dt.datetime.utcnow().isoformat()
            interval_h = int(cfg.get("interval_hours", 6))
            next_iso = (_dt.datetime.utcnow() +
                        _dt.timedelta(hours=interval_h)).isoformat()
            cfg["last_learn_at"] = now_iso
            cfg["next_learn_at"] = next_iso
            _agent_settings_save(cfg)

            await _broadcast({
                "type":          "agent_status",
                "last_learn_at": now_iso,
                "next_learn_at": next_iso,
                "interval_hours": interval_h,
                "auto_learn":    True,
            })
            logger.info(f"Agent auto-learn: done. Next run at {next_iso}")

        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning(f"Agent auto-learn loop error: {exc}")

        # Sleep until next cycle
        cfg = _agent_settings_load()
        interval_h = int(cfg.get("interval_hours", 6))
        await asyncio.sleep(interval_h * 3600)


# ── Agent memory endpoints ────────────────────────────────────────────────────

@app.get("/api/agent/settings")
async def get_agent_settings() -> JSONResponse:
    return JSONResponse(_agent_settings_load())


@app.post("/api/agent/settings")
async def save_agent_settings(request: Request) -> JSONResponse:
    body = await request.json()
    cfg  = _agent_settings_load()
    allowed = {"auto_learn", "interval_hours", "auto_analyze_goals"}
    for k, v in body.items():
        if k in allowed:
            cfg[k] = v
    _agent_settings_save(cfg)
    return JSONResponse(cfg)


@app.get("/api/agent/insights")
async def get_agent_insights() -> JSONResponse:
    cfg = _agent_settings_load()
    return JSONResponse({
        "insights":           _agent.get_insights(),
        "top_topics":         _agent.get_top_topics(15),
        "recommendations":    _agent.get_recommendations(6),
        "memory_size":        len(_agent.get_all().get("videos", {})),
        "auto_learn":         cfg.get("auto_learn", True),
        "interval_hours":     cfg.get("interval_hours", 6),
        "auto_analyze_goals": cfg.get("auto_analyze_goals", True),
        "last_learn_at":      cfg.get("last_learn_at", ""),
        "next_learn_at":      cfg.get("next_learn_at", ""),
    })


@app.post("/api/agent/learn")
async def trigger_agent_learn() -> JSONResponse:
    """Pull latest per-video stats from YouTube and update agent memory."""
    asyncio.create_task(_agent_learn_task())
    return JSONResponse({"status": "started"})


async def _agent_learn_task() -> None:
    await _task_start("agent_learn", "research", "", "Agent: syncing YouTube performance…")
    try:
        from config import YOUTUBE_API_KEY
        if not YOUTUBE_API_KEY:
            return
        vids = _scan_videos()
        uploaded = [(v["slug"], v["video_id"]) for v in vids if v.get("video_id")]
        if not uploaded:
            return
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        id_map = {vid_id: slug for slug, vid_id in uploaded}
        records = []
        for i in range(0, len(id_map), 50):
            batch = list(id_map.keys())[i:i+50]
            resp  = yt.videos().list(part="statistics,snippet,contentDetails", id=",".join(batch)).execute()
            for item in resp.get("items", []):
                vid_id = item["id"]
                slug   = id_map.get(vid_id, "")
                s      = item.get("statistics", {})
                pub    = item["snippet"].get("publishedAt", "")[:10]
                dur    = _parse_iso_duration(item.get("contentDetails", {}).get("duration", ""))
                script_words = 0
                sp = OUTPUT_DIR / slug / "script.txt"
                if sp.exists():
                    try:
                        script_words = len(sp.read_text(encoding="utf-8").split())
                    except Exception:
                        pass
                records.append({
                    "slug": slug, "keyword": slug.replace("_", " "), "video_id": vid_id,
                    "views": int(s.get("viewCount", 0)),
                    "likes": int(s.get("likeCount", 0)),
                    "comments": int(s.get("commentCount", 0)),
                    "duration_s": dur,
                    "upload_date": pub,
                    "script_words": script_words,
                })

        # ── v3: layer in real per-video Analytics (CTR, impressions,
        # retention curve, traffic sources) on top of the free Data API
        # numbers above. This is the piece that was previously entirely
        # missing — v[ctr]/v[watch_minutes] were hardcoded to None because
        # "per-video watch data requires Analytics API per-video query" (see
        # the old comment on this endpoint). Best-effort per video: a
        # non-YPP channel simply won't get impressions/CTR back, everything
        # else (retention, traffic sources, watch time) still populates.
        try:
            import youtube_analytics as _yta
            for rec in records:
                try:
                    extra = await asyncio.to_thread(
                        _yta.get_full_video_analytics, rec["video_id"], rec["upload_date"]
                    )
                except Exception as exc:
                    logger.debug(f"analytics fetch failed for {rec['slug']}: {exc}")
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
            logger.debug(f"per-video analytics layer skipped: {exc}")

        count = await asyncio.to_thread(_agent.record_batch, records)
        await _broadcast({"type": "log", "level": "INFO",
                          "text": f"🤖 Agent: learned from {count} videos"})
        await _broadcast({"type": "agent_updated",
                          "insights": _agent.get_insights(),
                          "recommendations": _agent.get_recommendations()})

        # Self-Optimization Engine: mine title/hook/thumbnail category
        # performance into db.learnings — this is what feeds prompt
        # evolution (self_optimize.get_prompt_evolution_context) back into
        # titles.py/hooks.py's generation prompts.
        try:
            import self_optimize as _so
            n_learnings = await asyncio.to_thread(_so.refresh_learnings)
            if n_learnings:
                await _broadcast({"type": "log", "level": "INFO",
                                  "text": f"🧠 Self-Optimization: {n_learnings} new learning(s) from variant performance"})
        except Exception as exc:
            logger.debug(f"Self-optimization refresh skipped: {exc}")

        # Also run goal check with fresh data
        await asyncio.to_thread(_run_goal_check)
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR",
                          "text": f"Agent learn failed: {exc}"})
    finally:
        await _task_end("agent_learn")


# ── Competitor Intelligence Engine ────────────────────────────────────────────

@app.get("/api/competitors")
async def list_competitors() -> JSONResponse:
    """Configured competitor channels + their most recent tracked videos."""
    import db as _db
    channels = _db.get_competitor_channels()
    top_videos = _db.get_top_competitor_videos(limit=30, since_days=30)
    return JSONResponse({"channels": channels, "top_videos": top_videos})


@app.get("/api/competitors/suggest")
async def suggest_competitors() -> JSONResponse:
    """
    Candidate channels to track, found from the channel's own seed topics —
    removes the "I don't have 5-10 handles memorized" friction that leaves
    the Competitor Intelligence Engine sitting idle with zero channels.
    """
    import competitor as _comp
    suggestions = await asyncio.to_thread(_comp.suggest_channels)
    return JSONResponse({"suggestions": suggestions})


@app.post("/api/competitors/add")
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
        settings["competitor_channel_ids"] = ids
        _cs.save(settings)
    return JSONResponse({"added": meta})


@app.delete("/api/competitors/{channel_id}")
async def remove_competitor(channel_id: str) -> JSONResponse:
    import channel_settings as _cs
    settings = _cs.load()
    ids = [c for c in (settings.get("competitor_channel_ids", []) or []) if c != channel_id]
    settings["competitor_channel_ids"] = ids
    _cs.save(settings)
    return JSONResponse({"removed": channel_id})


@app.post("/api/competitors/scan")
async def trigger_competitor_scan() -> JSONResponse:
    asyncio.create_task(_competitor_scan_task())
    return JSONResponse({"status": "started"})


async def _competitor_scan_task() -> None:
    await _task_start("competitor_scan", "research", "", "Competitor Intelligence: scanning tracked channels…")
    try:
        import competitor as _comp
        result = await asyncio.to_thread(_comp.run_competitor_scan)
        await _broadcast({
            "type": "log", "level": "INFO",
            "text": (f"🔎 Competitor scan: {result['channels_checked']} channel(s), "
                      f"{result['videos_seen']} video(s), "
                      f"{len(result['top_videos'])} flagged for deep analysis"),
        })
        await _broadcast({"type": "competitors_updated", "top_videos": result["top_videos"]})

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
        await _broadcast({"type": "log", "level": "ERROR", "text": f"Competitor scan failed: {exc}"})
    finally:
        await _task_end("competitor_scan")


async def _competitor_scan_loop() -> None:
    """Periodic competitor scan — interval configurable via channel_settings."""
    await asyncio.sleep(90)   # let the server finish starting up first
    while True:
        try:
            import channel_settings as _cs
            interval_h = int(_cs.get("competitor_scan_interval_hours", 12))
            if _cs.get("competitor_channel_ids"):
                await _competitor_scan_task()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning(f"Competitor scan loop error: {exc}")
            interval_h = 12
        await asyncio.sleep(max(1, interval_h) * 3600)


# ── Human Approval Dashboard ──────────────────────────────────────────────────
#
# Why this exists
# ----------------
# The Quality Gate (quality_gate.py) holds a video instead of uploading it
# when it fails threshold — but "held" needs somewhere a human can actually
# see it and decide. This surfaces every held video with the full picture
# the brief asks for (topic, competition, trend score, thumbnail, title,
# hook, predicted CTR/retention/views/subscribers, quality score, and a
# plain-language publish recommendation) and lets a human approve (upload
# anyway) or reject (leave unpublished) with one call — reusing the existing
# /api/upload/{slug} upload path rather than duplicating it.

def _review_queue_slugs() -> list[str]:
    """
    Slugs needing a human decision: either the Quality Gate explicitly held
    them, OR they have real production progress (a fully assembled video)
    but never reached a final disposition (uploaded / held / rejected /
    approved). That second category exists because a mid-pipeline failure
    — a network blip, an exhausted API credit balance, anything — used to
    leave the video completely invisible: not in this queue, not retried,
    just a wasted render sitting on disk with no trace anywhere except a
    log line. Dry-run videos land here too, by the same logic — a fully
    produced video that was never given an upload/discard decision is
    exactly what this queue is for, dry run or not.
    """
    if not OUTPUT_DIR.exists():
        return []
    slugs: list[str] = []
    for d in OUTPUT_DIR.iterdir():
        if not d.is_dir():
            continue
        if (d / "held_for_review.json").exists():
            slugs.append(d.name)
            continue
        if (d / "uploaded.txt").exists() or (d / "rejected.json").exists():
            continue   # already has a final disposition — nothing to review
        # approved_for_review.json without uploaded.txt = approved but the
        # upload never completed (older versions renamed before uploading):
        # keep it visible so it can be retried.
        if (d / "video.mp4").exists():
            slugs.append(d.name)   # stuck: real progress, no final disposition
    return slugs


def _build_review_detail(slug: str) -> dict | None:
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.is_dir():
        return None
    if (video_dir / "uploaded.txt").exists() or (video_dir / "rejected.json").exists():
        return None   # already resolved — not part of the queue

    import db as _db
    import quality_gate as _qg

    held_path = video_dir / "held_for_review.json"
    # The real keyword (punctuation intact) is stored by the gate/pipeline;
    # rebuilding it from the slug lost characters and broke the idea lookup.
    keyword = ((_db.get_video(slug) or {}).get("keyword") or slug.replace("_", " "))
    seo = {}
    seo_path = video_dir / "seo.json"
    if seo_path.exists():
        try:
            seo = json.loads(seo_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    approved_path = video_dir / "approved_for_review.json"
    if held_path.exists():
        held = json.loads(held_path.read_text(encoding="utf-8"))
    elif approved_path.exists():
        held = json.loads(approved_path.read_text(encoding="utf-8"))
        held["reasons"] = [*held.get("reasons", []),
                           "Approved earlier, but the upload never completed — approve again to retry."]
    elif (video_dir / "video.mp4").exists():
        # Stuck, not gate-held: never reached a final disposition. Could be
        # a dry run (gate is intentionally skipped for those) or a real run
        # that crashed after assembling the video but before finishing SEO/
        # thumbnail/upload. Distinguish by what's actually missing rather
        # than guessing.
        missing = [name for name, path in (
            ("SEO metadata", seo_path), ("thumbnail", video_dir / "thumbnail.jpg"),
        ) if not path.exists()]
        if missing:
            reasons = [f"Pipeline was interrupted before completing — missing: {', '.join(missing)}. "
                       f"Re-run the pipeline for this keyword to resume, or reject to discard."]
        else:
            reasons = ["Video was fully produced but never uploaded, held, or rejected — "
                       "most likely a dry run. Approve to publish it for real, or reject to discard."]
        held = {"quality_score": None, "scores": {}, "reasons": reasons}
    else:
        return None

    idea = next((i for i in _db.get_ideas(limit=1000)
                 if i.keyword.strip().lower() == keyword.strip().lower()), None)
    title_variants = _db.get_variants(slug, "title")
    thumb_variants = _db.get_variants(slug, "thumbnail")
    hook_variants = _db.get_variants(slug, "hook")
    chosen_title = next((v for v in title_variants if v.get("chosen")), None)
    chosen_thumb = next((v for v in thumb_variants if v.get("chosen")), None)
    chosen_hook = next((v for v in hook_variants if v.get("chosen")), None)

    last_err = video_dir / "last_upload_error.txt"
    if last_err.exists():
        held = {**held, "reasons": [*held.get("reasons", []),
                f"Last upload attempt failed: {last_err.read_text(encoding='utf-8')[:300]}"]}

    quality_score = held.get("quality_score")
    topic_score = idea.viral_score if idea else None
    estimate = _qg.estimate_views_and_subscribers(quality_score or 0, topic_score)

    if quality_score is None:
        recommendation = "Never gated — this video didn't fail a check, it just never finished the pipeline (see reasons). Verify it manually before publishing."
    elif quality_score >= _qg.MIN_QUALITY_SCORE:
        recommendation = "Borderline — gate passed on aggregate but flagged sub-checks. Review before publishing."
    elif quality_score >= _qg.MIN_QUALITY_SCORE - 15:
        recommendation = "Weak — several signals below floor. Publish only if you've reviewed the specific issues."
    else:
        recommendation = "Do not publish as-is — quality score is well below the floor across multiple checks."

    return {
        "slug": slug, "keyword": keyword,
        "title": seo.get("title") or (chosen_title or {}).get("content") or keyword,
        "title_alternatives": seo.get("title_alternatives", []),
        "hook": (chosen_hook or {}).get("content"),
        "thumbnail_url": f"/output/{slug}/thumbnail.jpg",
        "topic_score": topic_score,
        "competition_score": (idea.sub_scores.get("competition") if idea else None),
        "trend_score": (idea.sub_scores.get("trend_momentum") if idea else None),
        "title_score": (chosen_title or {}).get("score"),
        "thumbnail_score": (chosen_thumb or {}).get("score"),
        "hook_score": (chosen_hook or {}).get("score"),
        "predicted_ctr": held.get("scores", {}).get("predicted_ctr"),
        "predicted_retention": held.get("scores", {}).get("predicted_retention"),
        "predicted_views": estimate["predicted_views"],
        "predicted_subscribers": estimate["predicted_subscribers"],
        "quality_score": quality_score,
        "reasons": held.get("reasons", []),
        "publish_recommendation": recommendation,
    }


@app.get("/api/review/queue")
async def review_queue() -> JSONResponse:
    slugs = _review_queue_slugs()
    details = [d for d in (_build_review_detail(s) for s in slugs) if d]
    # Ungated/stuck videos (quality_score None) sort first — nobody has
    # evaluated them at all, which needs attention at least as much as a
    # low real score. Comparing None values directly raises TypeError, so
    # sort on (is_gated, score) instead of the raw score.
    details.sort(key=lambda d: (d.get("quality_score") is not None, d.get("quality_score") or 0))
    return JSONResponse({"queue": details})


@app.get("/api/review/{slug}")
async def review_detail(slug: str) -> JSONResponse:
    detail = _build_review_detail(slug)
    if not detail:
        return JSONResponse({"error": "not found or not held for review"}, status_code=404)
    return JSONResponse(detail)


@app.post("/api/review/{slug}/approve")
async def review_approve(slug: str) -> JSONResponse:
    """
    Human override: upload anyway. Works for Quality-Gate holds and for
    stuck/never-gated videos. held_for_review.json is only renamed to
    approved_for_review.json AFTER the upload succeeds, so a failed upload
    keeps the video in the review queue (with the error shown) instead of
    making it vanish unpublished.
    """
    video_dir = _safe_video_dir(slug)
    if video_dir is None or not video_dir.is_dir():
        return JSONResponse({"error": "not found"}, status_code=404)
    if not (video_dir / "video.mp4").exists():
        return JSONResponse({"error": "no assembled video for this keyword yet"}, status_code=400)
    if not (video_dir / "seo.json").exists():
        return JSONResponse({
            "error": "SEO metadata was never generated for this video — "
                     "re-run the pipeline for this keyword to resume it before it can be uploaded",
        }, status_code=400)

    resp = await manual_upload(slug, approved=True)
    try:
        import telegram_bot as _tg
        await asyncio.to_thread(
            _tg.send, f"✅ <b>Approved from review queue</b>\n🔑 {_tg.esc(slug.replace('_',' ')[:60])}")
    except Exception:
        pass
    return resp


@app.post("/api/review/{slug}/reject")
async def review_reject(slug: str) -> JSONResponse:
    """
    Leave unpublished. Assets stay on disk; the keyword is not retried
    automatically. Works with or without a held_for_review.json — a stuck/
    incomplete video can be rejected (discarded from the queue) too.
    """
    video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.is_dir():
        return JSONResponse({"error": "not found"}, status_code=404)

    held_path = video_dir / "held_for_review.json"
    data: dict = {}
    if held_path.exists():
        data = json.loads(held_path.read_text(encoding="utf-8"))
        held_path.unlink()
    data["rejected"] = True
    _atomic_write_text((video_dir / "rejected.json"), json.dumps(data, indent=2, ensure_ascii=False))
    try:
        import db as _db
        _db.set_video_state(slug, "rejected")
    except Exception:
        pass
    try:
        import telegram_bot as _tg
        await asyncio.to_thread(
            _tg.send, f"🚫 <b>Rejected from review queue</b>\n🔑 {_tg.esc(slug.replace('_',' ')[:60])}")
    except Exception:
        pass
    return JSONResponse({"status": "rejected", "slug": slug})


# ── Growth Intelligence Layer (Phase 3) ────────────────────────────────────────

@app.get("/api/intelligence/summary")
async def intelligence_summary() -> JSONResponse:
    import growth_intelligence as gi
    return JSONResponse(await asyncio.to_thread(gi.summary))


@app.post("/api/intelligence/ask")
async def intelligence_ask(request: Request) -> JSONResponse:
    """Body: {"question": "..."} — free-text growth question, grounded in real pipeline data."""
    body = await request.json()
    question = (body.get("question") or "").strip()
    if not question:
        return JSONResponse({"error": "question is required"}, status_code=400)
    import growth_intelligence as gi
    answer = await asyncio.to_thread(gi.ask, question)
    return JSONResponse({"question": question, "answer": answer})


# ── AI Engine Health ────────────────────────────────────────────────────────────

@app.get("/api/engines")
async def engines_health() -> JSONResponse:
    """Every AI engine (LLM-backed and data-driven) with live status/analysis."""
    import engine_registry as er
    return JSONResponse(await asyncio.to_thread(er.get_all_engine_health))


# ── Audience Insight Engine ─────────────────────────────────────────────────────

@app.get("/api/audience-insights")
async def audience_insights_list() -> JSONResponse:
    import db as _db
    return JSONResponse({"insights": _db.get_audience_insights(limit=50)})


@app.post("/api/audience-insights/run")
async def audience_insights_run() -> JSONResponse:
    asyncio.create_task(_audience_insights_task())
    return JSONResponse({"status": "started"})


async def _audience_insights_task() -> None:
    await _task_start("audience_insights", "research", "", "Audience Insight Engine: analyzing recent video comments…")
    try:
        import audience_insights as _ai
        result = await asyncio.to_thread(_ai.run_audience_insights)
        await _broadcast({
            "type": "log", "level": "INFO",
            "text": (f"🗨️ Audience insights: analyzed {result['analyzed_count']} video(s), "
                      f"{result['skipped_no_signal']} skipped (not enough comments)"),
        })
        await _broadcast({"type": "audience_insights_done", "result": result})
    except Exception as exc:
        await _broadcast({"type": "log", "level": "ERROR", "text": f"Audience insight run failed: {exc}"})
    finally:
        await _task_end("audience_insights")


# ── Channel SEO Optimizer ─────────────────────────────────────────────────────

_CHANNEL_SEO_FILE = BASE / "channel_seo.json"


def _channel_seo_load() -> dict:
    import state_store
    return state_store.load("channel_seo", {}, legacy=_CHANNEL_SEO_FILE)


def _channel_seo_save(data: dict) -> None:
    import state_store
    state_store.save("channel_seo", data)


@app.get("/api/channel-seo")
async def get_channel_seo() -> JSONResponse:
    """Return the last saved/applied channel SEO data."""
    return JSONResponse(_channel_seo_load())


@app.get("/api/channel-seo/current")
async def fetch_current_channel_seo() -> JSONResponse:
    """
    Fetch the LIVE channel description + keywords directly from YouTube API.
    All work runs in a thread (same pattern as _fetch_full_analytics) to avoid
    blocking the event loop with synchronous googleapiclient discovery calls.
    """
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"error": "YouTube not connected", "connected": False}, status_code=400)

    def _do_fetch() -> dict:
        import shlex
        import traceback
        from datetime import datetime as _dt
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build as _build
        from upload import SCOPES

        try:
            creds = Credentials.from_authorized_user_file(str(YOUTUBE_TOKEN_FILE), SCOPES)
            yt    = _build("youtube", "v3", credentials=creds)
            resp  = yt.channels().list(
                part="snippet,brandingSettings,statistics",
                mine=True,
            ).execute()

            items = resp.get("items", [])
            if not items:
                return {"connected": False, "error": "No channel found for this account"}

            item     = items[0]
            snippet  = item.get("snippet", {})
            branding = item.get("brandingSettings", {}).get("channel", {})
            stats    = item.get("statistics", {})

            raw_kw = branding.get("keywords", "")
            try:
                kw_list = shlex.split(raw_kw) if raw_kw else []
            except Exception:
                kw_list = [k.strip().strip('"') for k in raw_kw.split('"') if k.strip()]

            return {
                "connected":    True,
                "channel_id":   item["id"],
                "channel_name": snippet.get("title", ""),
                "description":  branding.get("description", "") or snippet.get("description", ""),
                "keywords":     kw_list,
                "country":      branding.get("country", ""),
                "subscribers":  int(stats.get("subscriberCount", 0)),
                "video_count":  int(stats.get("videoCount", 0)),
                "view_count":   int(stats.get("viewCount", 0)),
                "fetched_at":   _dt.utcnow().isoformat(),
            }
        except Exception as exc:
            tb = traceback.format_exc()
            logger.error(f"Channel SEO current fetch (thread): {exc}\n{tb}")
            return {"connected": False, "error": f"{type(exc).__name__}: {exc}"}

    result = await asyncio.to_thread(_do_fetch)
    if result.get("connected"):
        return JSONResponse(result)
    return JSONResponse(result, status_code=500)


@app.post("/api/channel-seo/analyze")
async def analyze_channel_seo(request: Request) -> JSONResponse:
    """
    Step 1: Analyze the current channel SEO and identify what's wrong.
    Returns structured analysis without generating a replacement yet.
    """
    body = await request.json()
    current_desc = body.get("current_description", "")
    current_kws  = body.get("current_keywords", [])

    try:
        import anthropic
        from config import ANTHROPIC_API_KEY, CLAUDE_MODEL
        from cost_tracker import record_call

        kw_str = ", ".join(current_kws) if current_kws else "(none)"
        prompt = f"""You are a YouTube SEO expert. Analyze this channel's current SEO and identify ALL issues and improvements needed.

CURRENT CHANNEL DESCRIPTION:
\"\"\"
{current_desc or "(empty — no description set)"}
\"\"\"

CURRENT CHANNEL KEYWORDS: {kw_str}

Return a JSON object with this exact structure (no markdown, just JSON):
{{
  "overall_grade": "A|B|C|D|F",
  "overall_score": 0-100,
  "description_issues": ["issue 1", "issue 2", ...],
  "keyword_issues": ["issue 1", "issue 2", ...],
  "missing_elements": ["what is missing", ...],
  "strengths": ["what is already good", ...],
  "priority_fixes": ["Most important fix", "Second fix", "Third fix"],
  "verdict": "One sentence summary of current state and what must be fixed"
}}

Be specific and actionable. If description is empty, say so clearly."""

        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        resp   = await asyncio.to_thread(
            client.messages.create,
            model=CLAUDE_MODEL,
            max_tokens=800,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw)

        analysis = json.loads(raw)
        try:
            record_call(stage="channel_seo_analyze", keyword="channel_seo",
                        model=CLAUDE_MODEL, input_tokens=resp.usage.input_tokens,
                        output_tokens=resp.usage.output_tokens)
        except Exception:
            pass
        return JSONResponse(analysis)

    except Exception as exc:
        logger.error(f"Channel SEO analyze: {exc}")
        return JSONResponse({"error": str(exc)}, status_code=500)


@app.post("/api/channel-seo/generate")
async def generate_channel_seo(request: Request) -> JSONResponse:
    """
    Step 2: Generate fully optimized channel SEO content.
    Accepts current description/keywords so Claude can see what exists and improve it.
    """
    body = await request.json()
    niche                = body.get("niche", "") or ""
    channel_name         = body.get("channel_name", "") or "My Channel"
    seed_topics          = body.get("seed_topics", []) or []
    top_videos           = body.get("top_videos", []) or []
    subscriber_count     = int(body.get("subscriber_count", 0))
    video_count          = int(body.get("video_count", 0))
    custom_notes         = body.get("custom_notes", "") or ""
    current_description  = body.get("current_description", "") or ""
    current_keywords     = body.get("current_keywords", []) or []
    analysis             = body.get("analysis", {}) or {}

    try:
        import anthropic
        from config import ANTHROPIC_API_KEY, CLAUDE_MODEL, CHANNEL_NICHE
        from cost_tracker import record_call

        effective_niche = niche or CHANNEL_NICHE
        topics_str      = ", ".join(seed_topics[:10]) if seed_topics else effective_niche
        top_vids_str    = "\n".join(
            f"  - {v.get('keyword', v.get('slug',''))}: {v.get('views', 0)} views"
            for v in top_videos[:5]
        ) if top_videos else "  (no data yet)"

        current_block = ""
        if current_description:
            current_block = f"""
CURRENT DESCRIPTION (what the channel has now — improve this):
\"\"\"{current_description}\"\"\"

CURRENT KEYWORDS: {', '.join(current_keywords) if current_keywords else '(none)'}

ANALYSIS ISSUES TO FIX: {'; '.join(analysis.get('priority_fixes', [])) if analysis else ''}
"""

        prompt = f"""You are a YouTube channel SEO expert. Generate fully optimized channel content.
{current_block}
Channel Name: {channel_name}
Niche: {effective_niche}
Stats: {subscriber_count} subscribers, {video_count} videos published
Seed topics: {topics_str}
Top performing videos (real YouTube data):
{top_vids_str}
{f"Notes: {custom_notes}" if custom_notes else ""}

{"TASK: The current description has problems. Write a SIGNIFICANTLY BETTER version that fixes all identified issues." if current_description else "TASK: The channel has no description. Write a complete optimized version from scratch."}

Return ONLY valid JSON (no markdown):
{{
  "description": "800-1000 character channel description. Open with value proposition. Embed 8-12 keywords naturally. Mention upload frequency. Close with subscribe CTA. Must be human-readable, NOT spammy.",
  "keywords": ["kw1","kw2",...],
  "improvement_notes": ["What was changed vs current and why", "..."],
  "trailer_hook": "30-second spoken channel trailer hook. Problem → solution → who it's for → CTA.",
  "banner_tagline": "Max 8 words. Punchy. Memorable.",
  "about_links": [{{"label": "...", "note": "..."}}],
  "featured_sections": [{{"title": "...", "type": "playlist|channel", "note": "..."}}],
  "seo_tips": ["Tip 1", "Tip 2", "Tip 3", "Tip 4", "Tip 5"]
}}

keywords: exactly 15 entries, mix broad + long-tail, ordered by search volume importance."""

        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        resp   = await asyncio.to_thread(
            client.messages.create,
            model=CLAUDE_MODEL,
            max_tokens=2200,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw)

        seo_data = json.loads(raw)
        try:
            record_call(stage="channel_seo", keyword="channel_seo",
                        model=CLAUDE_MODEL, input_tokens=resp.usage.input_tokens,
                        output_tokens=resp.usage.output_tokens)
        except Exception:
            pass

        result = {
            **seo_data,
            "generated_at":       __import__("datetime").datetime.utcnow().isoformat(),
            "applied":            False,
            "channel_name":       channel_name,
            "niche":              effective_niche,
            "current_description": current_description,
            "current_keywords":   current_keywords,
        }
        _channel_seo_save(result)
        return JSONResponse(result)

    except json.JSONDecodeError as exc:
        return JSONResponse({"error": f"AI returned invalid JSON: {exc}", "raw": raw[:500]}, status_code=500)
    except Exception as exc:
        logger.error(f"Channel SEO generate error: {exc}")
        return JSONResponse({"error": str(exc)}, status_code=500)


@app.post("/api/channel-seo/apply")
async def apply_channel_seo(request: Request) -> JSONResponse:
    """
    Apply the generated SEO data to the live YouTube channel via API:
    - Updates channel description (brandingSettings.channel.description)
    - Updates channel keywords (brandingSettings.channel.keywords)
    """
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"error": "YouTube not connected"}, status_code=400)

    body      = await request.json()
    desc      = body.get("description", "").strip()
    keywords  = body.get("keywords", [])

    if not desc:
        return JSONResponse({"error": "description is required"}, status_code=400)

    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials.from_authorized_user_file(str(YOUTUBE_TOKEN_FILE), [
            "https://www.googleapis.com/auth/youtube",
            "https://www.googleapis.com/auth/youtube.force-ssl",
        ])
        yt = build("youtube", "v3", credentials=creds)

        # Fetch current channel ID
        ch_resp = await asyncio.to_thread(
            lambda: yt.channels().list(part="id,brandingSettings", mine=True).execute()
        )
        items = ch_resp.get("items", [])
        if not items:
            return JSONResponse({"error": "Could not fetch channel"}, status_code=500)

        channel_id = items[0]["id"]
        # Build update body — preserve existing fields, only patch description + keywords
        branding = items[0].get("brandingSettings", {})
        ch_branding = branding.get("channel", {})
        ch_branding["description"] = desc[:1000]
        if keywords:
            ch_branding["keywords"] = " ".join(f'"{k}"' if " " in k else k for k in keywords[:15])

        update_body = {
            "id": channel_id,
            "brandingSettings": {
                **branding,
                "channel": ch_branding,
            },
        }

        result = await asyncio.to_thread(
            lambda: yt.channels().update(
                part="brandingSettings",
                body=update_body,
            ).execute()
        )

        # Save applied state
        saved = _channel_seo_load()
        saved["applied"] = True
        saved["applied_at"] = __import__("datetime").datetime.utcnow().isoformat()
        saved["applied_description"] = desc
        saved["applied_keywords"] = keywords
        _channel_seo_save(saved)

        await _broadcast({"type": "log", "level": "INFO",
                          "text": "✅ Channel SEO applied to YouTube — description + keywords updated"})
        return JSONResponse({"ok": True, "channel_id": channel_id})

    except Exception as exc:
        logger.error(f"Channel SEO apply error: {exc}")
        return JSONResponse({"error": str(exc)}, status_code=500)


@app.get("/api/channel-seo/score")
async def score_channel_seo(request: Request) -> JSONResponse:
    """
    Score the current channel description and keywords against SEO best practices.
    Returns a score (0-100) with breakdown and tips.
    """
    desc     = request.query_params.get("description", "")
    keywords = request.query_params.get("keywords", "")

    score    = 0
    issues   = []
    tips     = []

    # Length check (ideal 700-1000 chars)
    dlen = len(desc)
    if dlen >= 700:
        score += 20
    elif dlen >= 400:
        score += 12
        tips.append("Expand to 700-1000 characters for maximum SEO impact")
    else:
        score += 4
        issues.append(f"Description too short ({dlen} chars) — aim for 700-1000")

    # Has CTA
    cta_words = ["subscribe", "hit the bell", "click subscribe", "join us", "follow"]
    if any(w in desc.lower() for w in cta_words):
        score += 15
    else:
        issues.append("Missing subscribe CTA in description")

    # Has upload schedule mention
    schedule_words = ["every week", "weekly", "every day", "daily", "every month", "monday", "tuesday", "wednesday", "thursday", "friday"]
    if any(w in desc.lower() for w in schedule_words):
        score += 10
    else:
        tips.append("Mention your upload schedule to set viewer expectations")

    # Has links / social mention
    link_words = ["instagram", "twitter", "tiktok", "link in", "discord", "newsletter", "website", "check out"]
    if any(w in desc.lower() for w in link_words):
        score += 10
    else:
        tips.append("Add social media links or community links")

    # Keywords present in description
    kw_list = [k.strip().lower() for k in keywords.split(",") if k.strip()]
    kws_in_desc = sum(1 for k in kw_list if k in desc.lower())
    if kw_list:
        kw_ratio = kws_in_desc / len(kw_list)
        score += int(kw_ratio * 20)
        if kw_ratio < 0.3:
            tips.append("Embed more of your keywords naturally in the description")

    # Keywords count
    if len(kw_list) >= 12:
        score += 15
    elif len(kw_list) >= 8:
        score += 10
        tips.append("Add more keywords (aim for 12-15)")
    elif len(kw_list) > 0:
        score += 5
        issues.append(f"Only {len(kw_list)} keywords — add more (12-15 ideal)")
    else:
        issues.append("No keywords provided")

    # First 150 chars are most important (appear in Google snippets)
    if desc and len(desc) > 0:
        first_150 = desc[:150].lower()
        niche_words = keywords.lower().split(",")[:3] if keywords else []
        if any(nw.strip() in first_150 for nw in niche_words):
            score += 10
        else:
            tips.append("Put your most important keyword in the first 150 characters")

    score = min(100, score)
    grade = "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 else "D"

    return JSONResponse({
        "score":  score,
        "grade":  grade,
        "issues": issues,
        "tips":   tips,
        "length": dlen,
        "kw_count": len(kw_list),
        "kws_in_desc": kws_in_desc,
    })


# ── Telegram command listener ──────────────────────────────────────────────────

async def _start_telegram_listener() -> None:
    """Background task: start Telegram command listener with dashboard callbacks."""
    from config import TELEGRAM_BOT_TOKEN as _token
    if not _token:
        return

    try:
        from telegram_commands import start_listener
        from pathlib import Path as _Path

        def _get_status() -> dict:
            return {
                "running":         _running,
                "current_keyword": _current_keyword,
                "videos":          _scan_videos(),
            }

        async def _trigger_run(count: int, dry_run: bool) -> None:
            global _running
            if _running:
                return
            _running = True
            asyncio.create_task(_pipeline_task(count, dry_run))

        async def _trigger_short(keyword_or_slug: str) -> None:
            # Find matching output dir: try exact slug first, then fuzzy
            slug = re.sub(r"[^\w\s-]", "", keyword_or_slug.lower())
            slug = re.sub(r"\s+", "_", slug.strip())[:60]
            video_dir = _safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
            if not video_dir.exists():
                # Fuzzy: find first folder whose name contains all words
                words = slug.split("_")[:3]
                for d in sorted(OUTPUT_DIR.iterdir()):
                    if d.is_dir() and all(w in d.name for w in words):
                        video_dir = d
                        slug = d.name
                        break
            if not video_dir.exists():
                from telegram_bot import send
                await asyncio.to_thread(
                    send, f"❌ No video found for: <i>{keyword_or_slug[:60]}</i>\n"
                          "Use /videos to see available keywords.")
                return
            asyncio.create_task(_short_task(slug, video_dir))

        def _trigger_stop() -> None:
            global _stop_requested
            _stop_requested = True
            import runcontrol
            runcontrol.request_stop()

        def _get_analytics() -> dict:
            return _cached_analytics

        def _get_schedule() -> dict:
            _sf = BASE / "schedule.json"
            if _sf.exists():
                try:
                    return json.loads(_sf.read_text(encoding="utf-8"))
                except Exception:
                    pass
            return {"time": "09:00", "count": 1, "enabled": False}

        def _get_review_queue() -> list[dict]:
            return [d for d in (_build_review_detail(s) for s in _review_queue_slugs()) if d]

        async def _trigger_approve(slug: str) -> dict:
            resp = await review_approve(slug)
            return json.loads(bytes(resp.body).decode("utf-8"))

        async def _trigger_reject(slug: str) -> dict:
            resp = await review_reject(slug)
            return json.loads(bytes(resp.body).decode("utf-8"))

        async def _trigger_ask(question: str) -> str:
            import growth_intelligence as _gi
            return await asyncio.to_thread(_gi.ask, question)

        await start_listener(
            get_status=_get_status,
            trigger_run=_trigger_run,
            trigger_short=_trigger_short,
            get_analytics=_get_analytics,
            trigger_stop=_trigger_stop,
            get_schedule=_get_schedule,
            get_review_queue=_get_review_queue,
            trigger_approve=_trigger_approve,
            trigger_reject=_trigger_reject,
            trigger_ask=_trigger_ask,
        )
    except Exception as exc:
        logger.warning(f"Telegram listener failed to start: {exc}")


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import webbrowser
    import uvicorn

    print("=" * 55)
    print("  ytauto Dashboard  ->  http://127.0.0.1:8000")
    print("  Press Ctrl+C to stop")
    print("=" * 55)
    webbrowser.open("http://127.0.0.1:8000")
    uvicorn.run("dashboard:app", host="127.0.0.1", port=8000, reload=False)
