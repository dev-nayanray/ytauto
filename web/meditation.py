"""Meditation channel: run/stop, status, settings, review (approve/reject), channel connect, schedule.

The pipeline runs as a subprocess (python -m meditation) whose log is streamed
to the dashboard websocket, exactly like the main pipeline — a 60-minute
render can take a while and must never block the web server.
"""
import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from jsonio import atomic_write_json, read_json
from web import core as _core

router = APIRouter()

_proc: dict[str, Any] = {"running": False}


def _s():
    from meditation import settings as med_settings
    return med_settings.load()


def _safe_dir(slug: str) -> Path | None:
    s = _s()
    if not slug or "/" in slug or "\\" in slug or slug in (".", "..") or not slug.startswith("med_"):
        return None
    d = (s.out_root / slug).resolve()
    try:
        d.relative_to(s.out_root.resolve())
    except ValueError:
        return None
    return d


def _videos(limit: int = 50) -> list[dict]:
    s = _s()
    if not s.out_root.exists():
        return []
    try:
        import db as _db
        states = {r["slug"]: r for r in _db.get_video_states() if r["slug"].startswith("med_")}
    except Exception:
        states = {}
    out = []
    for d in sorted((p for p in s.out_root.iterdir() if p.is_dir() and p.name.startswith("med_")),
                    key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        seo = read_json(d / "seo.json", default={}) or {}
        man = read_json(d / "manifest.json", default={}) or {}
        held = read_json(d / "held_for_review.json", default=None)
        vid = (d / "uploaded.txt").read_text().strip() if (d / "uploaded.txt").exists() else None
        st = states.get(d.name, {})
        out.append({
            "slug": d.name, "title": seo.get("title") or d.name, "theme": man.get("theme"),
            "minutes": man.get("minutes") or seo.get("minutes"), "video_id": vid,
            "state": st.get("state"), "last_error": st.get("last_error"),
            "held_reasons": (held or {}).get("reasons") if held else None,
            "rejected": (d / "rejected.json").exists(),
            "publish_at": (d / "publish_at.txt").read_text().strip() if (d / "publish_at.txt").exists() else None,
            "thumbnail": f"/output_meditation/{d.name}/thumbnail.jpg" if (d / "thumbnail.jpg").exists() else None,
            "has_video": (d / "video.mp4").exists(),
            "image_sources": sorted(set(man.get("image_sources") or [])),
        })
    return out


@router.get("/api/meditation/status")
async def meditation_status() -> JSONResponse:
    import os
    import runcontrol
    from meditation import settings as med_settings
    from meditation.music import library_tracks
    from meditation.themes import THEMES
    s = _s()
    ai = "openai" if os.environ.get("OPENAI_API_KEY") else ("stability" if os.environ.get("STABILITY_API_KEY") else None)
    sched = (read_json(_core.BASE / "schedule.json", default={}) or {}).get("meditation", {})
    return JSONResponse({
        "settings": med_settings.as_dict(s),
        "problems": s.validate(),
        "themes": {k: {"label": v["label"], "purpose": v["purpose"]} for k, v in THEMES.items()},
        "channel_connected": s.token_path.exists(),
        "running": _proc["running"] or bool(runcontrol.lock_holder(runcontrol.MEDITATION_LOCK_FILE)),
        "library_tracks": [p.name for p in library_tracks(s.music_path)][:200],
        "ai_provider": ai,
        "pexels": bool(os.environ.get("PEXELS_API_KEY")),
        "schedule": sched,
        "videos": await asyncio.to_thread(_videos),
    })


@router.post("/api/meditation/settings")
async def meditation_settings_save(request: Request) -> JSONResponse:
    from meditation import settings as med_settings
    body = await request.json()
    s = med_settings.save(body if isinstance(body, dict) else {})
    return JSONResponse({"ok": not s.validate(), "problems": s.validate(), "settings": med_settings.as_dict(s)})


async def _run_task(count: int, minutes: float | None, theme: str | None, dry_run: bool) -> None:
    _proc["running"] = True
    try:
        cmd = [sys.executable, "-u", "-m", "meditation", "run", "--count", str(count)]
        if minutes:
            cmd += ["--minutes", str(minutes)]
        if theme:
            cmd += ["--theme", theme]
        if dry_run:
            cmd.append("--dry-run")
        await _core._broadcast({"type": "log", "level": "INFO", "text": f"🧘 Meditation run started ({count} video(s))"})
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, cwd=str(_core.BASE))
        async for raw in proc.stdout:  # type: ignore[union-attr]
            text = raw.decode("utf-8", errors="replace").rstrip()
            if text:
                level = "ERROR" if "[ERROR]" in text else ("WARNING" if "[WARNING]" in text else "INFO")
                await _core._broadcast({"type": "log", "level": level, "text": f"[meditation] {text}"})
        await proc.wait()
        await _core._broadcast({"type": "meditation_end", "exit_code": proc.returncode})
    finally:
        _proc["running"] = False


@router.post("/api/meditation/run")
async def meditation_run(request: Request) -> JSONResponse:
    import runcontrol
    try:
        body = await request.json()
    except Exception:
        body = {}
    if _proc["running"] or runcontrol.lock_holder(runcontrol.MEDITATION_LOCK_FILE):
        return JSONResponse({"error": "a meditation run is already in progress"}, status_code=409)
    count = max(1, min(int(body.get("count", 1) or 1), 3))
    minutes = float(body["minutes"]) if body.get("minutes") else None
    theme = body.get("theme") or None
    from meditation.themes import THEMES
    if theme and theme not in THEMES:
        return JSONResponse({"error": f"unknown theme {theme}"}, status_code=400)
    _proc["running"] = True
    asyncio.create_task(_run_task(count, minutes, theme, bool(body.get("dry_run"))))
    return JSONResponse({"status": "started", "count": count})


@router.post("/api/meditation/stop")
async def meditation_stop() -> JSONResponse:
    import runcontrol
    runcontrol.request_stop(runcontrol.MEDITATION_STOP_FILE)
    await _core._broadcast({"type": "log", "level": "WARNING",
                            "text": "[meditation] Stop requested — finishing the current segment, resume later by running again"})
    return JSONResponse({"status": "stop_requested"})


@router.post("/api/meditation/connect")
async def meditation_connect() -> JSONResponse:
    """Open the Google login in a browser on this PC and save the meditation channel's token."""
    from meditation.publish import connect_channel
    try:
        title = await asyncio.to_thread(connect_channel, _s())
        return JSONResponse({"ok": True, "channel": title})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@router.post("/api/meditation/{slug}/approve")
async def meditation_approve(slug: str) -> JSONResponse:
    d = _safe_dir(slug)
    if d is None or not (d / "video.mp4").exists() or not (d / "seo.json").exists():
        return JSONResponse({"error": "video not found or not finished"}, status_code=404)

    async def _task() -> None:
        from meditation.publish import upload_meditation
        try:
            meta = json.loads((d / "seo.json").read_text(encoding="utf-8"))
            vid = await asyncio.to_thread(upload_meditation, d / "video.mp4", d / "thumbnail.jpg",
                                          meta, d, _s(), True)
            held = d / "held_for_review.json"
            if held.exists():
                held.rename(d / "approved_for_review.json")
            import db as _db
            pa = d / "publish_at.txt"
            _db.set_video_state(slug, "scheduled", video_id=vid,
                                publish_at=pa.read_text().strip() if pa.exists() else None)
            await _core._broadcast({"type": "log", "level": "INFO", "text": f"[meditation] Uploaded {slug} → {vid}"})
        except Exception as exc:
            (d / "last_upload_error.txt").write_text(str(exc), encoding="utf-8")
            await _core._broadcast({"type": "log", "level": "ERROR", "text": f"[meditation] Upload failed: {exc}"})

    asyncio.create_task(_task())
    return JSONResponse({"status": "upload_started"})


@router.post("/api/meditation/{slug}/reject")
async def meditation_reject(slug: str) -> JSONResponse:
    d = _safe_dir(slug)
    if d is None or not d.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    atomic_write_json(d / "rejected.json", {"rejected": True, "at": datetime.now().isoformat()})
    try:
        import db as _db
        _db.set_video_state(slug, "rejected")
    except Exception:
        pass
    return JSONResponse({"ok": True})


@router.post("/api/meditation/schedule")
async def meditation_schedule(request: Request) -> JSONResponse:
    """Daily auto-run: {"enabled": true, "time": "02:30", "count": 1, "minutes": 60}."""
    body = await request.json()
    sf = _core.BASE / "schedule.json"
    cfg = read_json(sf, default={}) or {}
    cfg["meditation"] = {
        "enabled": bool(body.get("enabled")),
        "time": str(body.get("time") or "02:30")[:5],
        "count": max(1, min(int(body.get("count", 1) or 1), 3)),
        "minutes": float(body["minutes"]) if body.get("minutes") else None,
    }
    atomic_write_json(sf, cfg)
    return JSONResponse({"ok": True, "schedule": cfg["meditation"]})


async def _meditation_scheduler_loop() -> None:
    """Fire the meditation pipeline once per day at/after its scheduled time (2 h catch-up window)."""
    import runcontrol
    while True:
        try:
            await asyncio.sleep(30)
            cfg = (read_json(_core.BASE / "schedule.json", default={}) or {}).get("meditation") or {}
            if not cfg.get("enabled"):
                continue
            hh, mm = (int(x) for x in str(cfg.get("time", "02:30")).split(":"))
            now = datetime.now()
            due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            today = now.strftime("%Y-%m-%d")
            state_file = _core.BASE / "data" / "meditation_scheduler_state.json"
            if (read_json(state_file, default={}) or {}).get("last_fired_date") == today:
                continue
            if not (due <= now <= due + timedelta(hours=2)):
                continue
            if _proc["running"] or runcontrol.lock_holder(runcontrol.MEDITATION_LOCK_FILE):
                continue
            atomic_write_json(state_file, {"last_fired_date": today, "fired_at": now.isoformat()})
            _proc["running"] = True
            asyncio.create_task(_run_task(int(cfg.get("count", 1)), cfg.get("minutes"), None, False))
        except asyncio.CancelledError:
            break
        except Exception as exc:
            _core.logger.debug(f"Meditation scheduler error: {exc}")
