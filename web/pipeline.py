"""Pipeline run/stop, schedule, logs, health, keyword queue and research.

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

from web import core as _core
from web import growth as _growth
from web.core import logger, BASE

router = APIRouter()


_SCHEDULE_FILE = BASE / "schedule.json"


def _read_schedule_file() -> dict:
    try:
        data = json.loads(_SCHEDULE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


@router.get("/api/schedule")
async def get_schedule() -> JSONResponse:
    cfg = _read_schedule_file()
    return JSONResponse({"time": cfg.get("time", "09:00"), "count": cfg.get("count", 1),
                         "enabled": bool(cfg.get("enabled", False))})


@router.post("/api/schedule")
async def save_schedule(request: Request) -> JSONResponse:
    """Save the main pipeline's daily run. schedule.json also holds the meditation schedule
    ("meditation" key), so only time / count / enabled are changed and everything else is kept."""
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError
    except Exception:
        return JSONResponse({"error": "send the schedule as JSON"}, status_code=400)
    cfg = _read_schedule_file()
    if "time" in body:
        t = str(body["time"] or "")
        try:
            hh, mm = (int(x) for x in t.split(":"))
            if not (0 <= hh < 24 and 0 <= mm < 60):
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "time must be HH:MM"}, status_code=400)
        cfg["time"] = f"{hh:02d}:{mm:02d}"
    if "count" in body:
        try:
            cfg["count"] = max(1, min(int(body["count"]), 10))
        except (TypeError, ValueError):
            return JSONResponse({"error": "count must be a number"}, status_code=400)
    if "enabled" in body:
        cfg["enabled"] = bool(body["enabled"])
    cfg.setdefault("time", "09:00")
    cfg.setdefault("count", 1)
    cfg.setdefault("enabled", False)
    _atomic_write_text(_SCHEDULE_FILE, json.dumps(cfg, indent=2))
    return JSONResponse({"status": "saved", "time": cfg["time"], "count": cfg["count"],
                         "enabled": cfg["enabled"]})


@router.post("/api/run")
async def start_run(count: int = 1, dry_run: bool = False) -> JSONResponse:
    if _core._running:
        return JSONResponse({"error": "Pipeline already running"}, status_code=409)
    import runcontrol
    holder = runcontrol.lock_holder()
    if holder:
        return JSONResponse({"error": f"Pipeline already running in another process (PID {holder})"},
                            status_code=409)
    count = max(1, min(int(count), 5))
    _core._running = True
    asyncio.create_task(_pipeline_task(count, dry_run))
    return JSONResponse({"status": "started", "count": count, "dry_run": dry_run})


async def _pipeline_task(count: int, dry_run: bool) -> None:
    _core._stop_requested = False
    _core._current_keyword = ""
    try:
        cmd = [sys.executable, "-u", str(_core.BASE / "master.py"), "--count", str(count)]
        if dry_run:
            cmd.append("--dry-run")

        await _core._broadcast({"type": "pipeline_start", "count": count, "dry_run": dry_run})

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(_core.BASE),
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
            await _core._broadcast({"type": "log", "level": level, "text": text})
            # Track current keyword server-side for Telegram /status
            kw_match = re.search(r"VIDEO \d+:\s+(.+)$", text)
            if kw_match:
                _core._current_keyword = kw_match.group(1).strip()
            # Stop is handled by master.py itself: it checks the STOP flag
            # file (written by /api/pipeline/stop) before each video and
            # exits cleanly after the one in progress.

        await proc.wait()
        _core._current_keyword = ""
        vids = _core._scan_videos()
        await _core._broadcast({
            "type":      "pipeline_end",
            "exit_code": proc.returncode,
            "videos":    vids,
        })
        # Auto-learn from newly uploaded videos after pipeline completes
        if proc.returncode == 0:
            asyncio.create_task(_growth._agent_learn_task())

        # Daily Telegram summary after any completed run
        try:
            from telegram_bot import notify_daily_summary
            uploaded = sum(1 for v in vids if v.get("video_id"))
            assembled = sum(1 for v in vids if v.get("stages", {}).get("assemble"))
            ca = _core._cached_analytics.get("channel_analytics", {})
            await asyncio.to_thread(notify_daily_summary, {
                "assembled":   assembled,
                "uploaded":    uploaded,
                "views":       ca.get("views", 0),
                "subs":        _core._cached_analytics.get("channel", {}).get("subscribers", 0),
                "watch_hours": round(ca.get("estimatedMinutesWatched", 0) / 60, 1),
                "ypp_pct":     min(100.0, round(ca.get("estimatedMinutesWatched", 0) / 60 / 4000 * 100, 1)),
            })
        except Exception:
            pass
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR", "text": f"Dashboard error: {exc}"})
        await _core._broadcast({"type": "pipeline_end", "exit_code": -1, "videos": _core._scan_videos()})
    finally:
        _core._running = False
        _core._current_keyword = ""


@router.get("/api/logs")
async def get_logs() -> JSONResponse:
    """Return the last 300 lines of log.txt."""
    log_file = _core.BASE / "log.txt"
    if not log_file.exists():
        return JSONResponse({"lines": []})
    try:
        from security import redact
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        # Older log lines may predate the RedactingFilter — mask on the way out too.
        return JSONResponse({"lines": [redact(l) for l in lines[-300:]]})
    except Exception as exc:
        return JSONResponse({"lines": [], "error": str(exc)})


@router.get("/api/logs/download")
async def download_logs():
    """Download the full log.txt file."""
    from fastapi.responses import FileResponse
    log_file = _core.BASE / "log.txt"
    if not log_file.exists():
        return JSONResponse({"error": "No log file"}, status_code=404)
    from fastapi.responses import Response
    from security import redact
    text = redact(log_file.read_text(encoding="utf-8", errors="replace"))
    return Response(text, media_type="text/plain",
                    headers={"Content-Disposition": 'attachment; filename="ytauto.log"'})


@router.get("/healthz")
async def healthz() -> JSONResponse:
    """Unauthenticated liveness probe (no details). "app" lets the desktop app tell ytauto from another
    program that happens to use the same port."""
    return JSONResponse({"status": "ok", "app": "ytauto"})


@router.get("/api/health")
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
    checks["disk_free_gb"] = round(_sh.disk_usage(str(_core.BASE)).free / 1e9, 1)
    checks["pipeline_running"] = _core._running or bool(runcontrol.lock_holder())
    checks["budget"] = _ct.check_budget()

    status = "ok"
    if any(l == "warning" for l, _ in problems) or checks["anthropic_credit_exhausted"] \
            or checks["youtube_quota"]["exhausted"] or checks["disk_free_gb"] < 5 \
            or not checks["budget"]["within_budget"]:
        status = "degraded"
    if any(l == "error" for l, _ in problems) or checks["database"] != "ok":
        status = "error"
    return JSONResponse({"status": status, "checks": checks})


@router.get("/api/system/info")
async def system_info() -> JSONResponse:
    """Return system health info."""
    import platform
    import shutil
    disk = shutil.disk_usage(str(_core.BASE))
    videos = _core._scan_videos()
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
        "secrets_ok":     __import__("upload").secrets_ready(),
        "pipeline_running": _core._running,
        "youtube_quota":  __import__("yt_quota").summary(),
    })


@router.post("/api/pipeline/stop")
async def pipeline_stop() -> JSONResponse:
    if not _core._running:
        return JSONResponse({"status": "not_running"})
    _core._stop_requested = True
    import runcontrol
    runcontrol.request_stop()
    await _core._broadcast({"type": "log", "level": "WARNING",
                      "text": "⛔ Stop requested — will halt after current video."})
    return JSONResponse({"status": "stop_requested"})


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
    import datetime as _dt
    from jsonio import read_json, atomic_write_json

    while True:
        try:
            await asyncio.sleep(30)
            sf = _core.BASE / "schedule.json"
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
            if _core._running:
                continue   # try again on the next tick — still inside the window

            atomic_write_json(_SCHEDULER_STATE, {"last_fired_date": today, "fired_at": now.isoformat()})
            count = int(cfg.get("count", 1))
            _core.logger.info(f"Scheduler: firing pipeline count={count} (scheduled {sched_time})")
            await _core._broadcast({"type": "log", "level": "INFO",
                              "text": f"⏰ Scheduler: auto-starting pipeline ({count} video(s))"})
            _core._running = True
            # master.py sends the Telegram "pipeline started" message itself.
            asyncio.create_task(_pipeline_task(count, False))

        except asyncio.CancelledError:
            break
        except Exception as exc:
            _core.logger.debug(f"Scheduler loop error: {exc}")


@router.get("/api/keywords/queue")
async def get_keyword_queue() -> JSONResponse:
    from keywords_queue import load_queue
    return JSONResponse({"queue": load_queue()})


@router.post("/api/keywords/queue")
async def add_to_keyword_queue(req: Request) -> JSONResponse:
    from keywords_queue import add_keywords, load_queue
    body = await req.json()
    keywords = body.get("keywords") or ([body["keyword"]] if body.get("keyword") else [])
    keywords = [k.strip() for k in keywords if k.strip()]
    if not keywords:
        return JSONResponse({"error": "no keywords provided"}, status_code=400)
    added = add_keywords(keywords, added_by="user")
    q = load_queue()
    await _core._broadcast({"type": "queue_update", "queue": q})
    return JSONResponse({"added": added, "queue": q})


@router.delete("/api/keywords/queue/{keyword}")
async def remove_from_keyword_queue(keyword: str) -> JSONResponse:
    from urllib.parse import unquote
    from keywords_queue import remove_keyword, load_queue
    removed = remove_keyword(unquote(keyword))
    q = load_queue()
    await _core._broadcast({"type": "queue_update", "queue": q})
    return JSONResponse({"removed": removed, "queue": q})


@router.post("/api/keywords/research")
async def trigger_keyword_research() -> JSONResponse:
    asyncio.create_task(_research_task())
    return JSONResponse({"status": "started"})


@router.get("/api/research/preview")
async def research_preview() -> JSONResponse:
    """Return a fresh set of keyword ideas without adding them to the queue."""
    try:
        from research import get_trending_keywords
        keywords = await asyncio.to_thread(get_trending_keywords, 10)
        # Don't mark as used — this is just a preview
        return JSONResponse({"keywords": keywords, "count": len(keywords)})
    except Exception as exc:
        return JSONResponse({"error": str(exc), "keywords": []}, status_code=500)


@router.get("/api/research/used")
async def get_used_keywords() -> JSONResponse:
    """Return the rolling used-keyword log."""
    try:
        from research import _load_used
        used = _load_used()
        return JSONResponse({"count": len(used), "used": used})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def _research_task() -> None:
    await _core._task_start("research", "research", "", "Running keyword research…")
    await _core._broadcast({"type": "log", "level": "INFO",
                      "text": "🔍 Keyword research starting — fetching trends…"})
    try:
        from research import get_trending_keywords
        from keywords_queue import add_keywords, load_queue
        keywords = await asyncio.to_thread(get_trending_keywords, 10)
        added = add_keywords(keywords, added_by="research")
        q = load_queue()
        await _core._broadcast({"type": "queue_update", "queue": q})
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"🔍 Research done — {added} new keyword(s) added to queue"})
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Keyword research failed: {exc}"})
    finally:
        await _core._task_end("research")


@router.get("/api/tasks")
async def get_active_tasks() -> JSONResponse:
    return JSONResponse({"tasks": list(_core._active_tasks.values())})
