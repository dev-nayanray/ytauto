"""Shared dashboard state and helpers (websocket broadcast, task tracker, video scanner).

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
import time as _time


logger = logging.getLogger("dashboard")
BASE = Path(__file__).resolve().parent.parent


_ws_clients: list[WebSocket] = []
_restart_telegram = None   # set by dashboard.py: async () -> restart the Telegram command listener


_running: bool = False


_stop_requested: bool = False


_oauth_running: bool = False


_current_keyword: str = ""


_cached_analytics: dict = {}
_channel_analytics_cache: dict[str, dict] = {}   # channel_id -> latest analytics payload


_active_tasks: dict[str, dict] = {}   # task_id -> {type, slug, description, started_at}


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
