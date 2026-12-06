"""
Visual dashboard for the ytauto pipeline.

Run:  python dashboard.py
Open: http://127.0.0.1:8000

This module only builds the FastAPI app: middleware, static files, the
page, the websocket, background loops and the Telegram listener. The API
routes live in the web/ package, one module per area:

  web/core.py         shared state, websocket broadcast, task tracker, video scanner
  web/youtube.py      OAuth connection, channel info, analytics
  web/videos.py       per-video actions (upload, shorts, Drive, Sheets, replies), settings
  web/pipeline.py     run/stop, schedule + scheduler loop, logs, health, keyword queue
  web/review.py       Quality Gate review queue (approve / reject)
  web/growth.py       milestones, costs, goals, agent, competitors, intelligence
  web/channel_seo.py  channel-level SEO tools
  web/ops.py          AI Operations Manager: chat, approvals, reports, health, audit log
"""
import asyncio
import json
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# Windows requires ProactorEventLoop for subprocess support
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE = Path(__file__).parent
sys.path.insert(0, str(BASE))

from config import OUTPUT_DIR, YOUTUBE_TOKEN_FILE, setup_logging  # noqa: E402

setup_logging()
OUTPUT_DIR.mkdir(exist_ok=True)

from web import core as _core  # noqa: E402
from web import ai_guard as _ai_guard_routes, channel_seo, growth, meditation, ops, pipeline, review, tutorial, videos, youtube  # noqa: E402
from web import growth as _growth, pipeline as _pipeline, review as _review, videos as _videos  # noqa: E402

logger = _core.logger


def _check_token_scopes() -> None:
    """Note (once) when Drive backups / Sheets sync have no login yet — they use their own."""
    try:
        from upload import workspace_token_file
        if workspace_token_file() is None:
            logger.info("Google Drive & Sheets are not connected (Account page) — backups and sheet sync are off.")
    except Exception:
        pass


_check_token_scopes()


@asynccontextmanager
async def lifespan(app_: FastAPI):  # type: ignore[override]
    _telegram["task"] = asyncio.create_task(_start_telegram_listener())
    asyncio.create_task(_migrate_channels())
    _core._restart_telegram = _restart_telegram_listener   # called when Settings saves Telegram keys
    tasks = [
        asyncio.create_task(_pipeline._scheduler_loop()),
        asyncio.create_task(_growth._milestone_checker_loop()),
        asyncio.create_task(_growth._goal_checker_loop()),
        asyncio.create_task(_growth._agent_auto_learn_loop()),
        asyncio.create_task(_growth._competitor_scan_loop()),
        asyncio.create_task(meditation._meditation_scheduler_loop()),
        asyncio.create_task(_ops_loop()),
    ]
    yield
    for t in tasks + [_telegram["task"]]:
        if t:
            t.cancel()


_telegram: dict = {"task": None}


async def _ops_loop() -> None:
    """AI Operations Manager: daily brief, weekly report, watchdog, approval expiry."""
    try:
        from ops.scheduler import ops_loop
        await ops_loop(broadcast=_core._broadcast)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _core.logger.warning(f"AI Manager loop stopped: {exc}")


async def _migrate_channels() -> None:
    """Register YouTube logins made before the multi-channel registry (runs once, cheap)."""
    try:
        import channels
        done = await asyncio.to_thread(channels.migrate_legacy)
        for line in done:
            _core.logger.info(f"Channel registered: {line}")
    except Exception as exc:
        _core.logger.warning(f"Channel registry migration skipped: {exc}")


async def _restart_telegram_listener() -> None:
    """Stop the running Telegram listener (if any) and start it with the current token."""
    old = _telegram.get("task")
    if old and not old.done():
        old.cancel()
        try:
            await old
        except (asyncio.CancelledError, Exception):
            pass
    _telegram["task"] = asyncio.create_task(_start_telegram_listener())


app = FastAPI(title="ytauto Dashboard", lifespan=lifespan)

# Every route, the /output static files and the /ws websocket require auth —
# see security.py (DASHBOARD_TOKEN, or loopback-only when it isn't set).
from security import DashboardAuthMiddleware  # noqa: E402
app.add_middleware(DashboardAuthMiddleware)

app.mount("/output", StaticFiles(directory=str(OUTPUT_DIR)), name="output")
# Meditation channel files (thumbnails / previews) — same auth middleware applies.
from meditation.settings import load as _med_settings  # noqa: E402
_med_root = _med_settings().out_root
_med_root.mkdir(parents=True, exist_ok=True)
app.mount("/output_meditation", StaticFiles(directory=str(_med_root)), name="output_meditation")
from tutorial.settings import load as _tut_settings  # noqa: E402
_tut_root = _tut_settings().out_root
_tut_root.mkdir(parents=True, exist_ok=True)
app.mount("/output_tutorial", StaticFiles(directory=str(_tut_root)), name="output_tutorial")
_tmpl = Jinja2Templates(directory=str(BASE / "templates"))

for _module in (youtube, videos, pipeline, review, growth, channel_seo, meditation, tutorial, ops, _ai_guard_routes):
    app.include_router(_module.router)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return _tmpl.TemplateResponse(request=request, name="index.html")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    _core._ws_clients.append(ws)
    try:
        # Send current state immediately on connect
        channel: dict = {}
        if YOUTUBE_TOKEN_FILE.exists():
            try:
                channel = await asyncio.to_thread(_core._fetch_channel_info)
            except Exception:
                pass
        stype = _core._secrets_type()
        from upload import secrets_ready
        try:
            from meditation import settings as _ms
            med_ok = _ms.load().token_path.exists()
            import channels as _ch
            med_channel = _ch.channel_title("meditation") if med_ok else None
        except Exception:
            med_ok, med_channel = False, None
        await ws.send_json({
            "type":          "init",
            "running":       _core._running,
            "videos":        _core._scan_videos(),
            "token_ok":      YOUTUBE_TOKEN_FILE.exists(),
            "secrets_ok":    secrets_ready(),
            "secrets_type":  stype,
            "meditation_connected": med_ok,
            "meditation_channel":   med_channel,
            "oauth_running": _core._oauth_running,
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
        if ws in _core._ws_clients:
            _core._ws_clients.remove(ws)


# ── Goal + Agent memory init ──────────────────────────────────────────────────
import goals as _goals  # noqa: E402

_goals.seed_default_goals()   # creates starter goals on first launch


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
                "running":         _core._running,
                "current_keyword": _core._current_keyword,
                "videos":          _core._scan_videos(),
            }

        async def _trigger_run(count: int, dry_run: bool) -> None:
            import runcontrol
            if _core._running or runcontrol.lock_holder():
                return
            _core._running = True
            asyncio.create_task(_pipeline._pipeline_task(count, dry_run))

        async def _trigger_short(keyword_or_slug: str) -> None:
            # Find matching output dir: try exact slug first, then fuzzy
            from config import slugify
            slug = slugify(keyword_or_slug)
            video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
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
            asyncio.create_task(_videos._short_task(slug, video_dir))

        def _trigger_stop() -> None:
            _core._stop_requested = True
            import runcontrol
            runcontrol.request_stop()

        def _get_analytics() -> dict:
            return _core._cached_analytics

        def _get_schedule() -> dict:
            _sf = _core.BASE / "schedule.json"
            if _sf.exists():
                try:
                    return json.loads(_sf.read_text(encoding="utf-8"))
                except Exception:
                    pass
            return {"time": "09:00", "count": 1, "enabled": False}

        def _get_review_queue() -> list[dict]:
            return [d for d in (_review._build_review_detail(s) for s in _review._review_queue_slugs()) if d]

        async def _trigger_approve(slug: str) -> dict:
            resp = await _review.review_approve(slug)
            return json.loads(bytes(resp.body).decode("utf-8"))

        async def _trigger_reject(slug: str) -> dict:
            resp = await _review.review_reject(slug)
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
        _core.logger.warning(f"Telegram listener failed to start: {exc}")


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
