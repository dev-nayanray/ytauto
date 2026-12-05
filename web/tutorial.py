"""Tutorial Studio routes: run/stop, live status, settings, videos, approve/upload, manual upload kit."""
import asyncio
import io
import json
import os
import re
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from jsonio import atomic_write_json, read_json
from web import core as _core

router = APIRouter()
_proc: dict[str, Any] = {"running": False, "log": deque(maxlen=300)}
_uploading: set[str] = set()
_el_check: dict[str, tuple[float, bool, str]] = {}          # ElevenLabs key check, by key fingerprint
_previews: dict[tuple, bytes] = {}                           # character preview pictures


def _s():
    from tutorial import settings as ts
    return ts.load()


def _safe_dir(slug: str) -> Path | None:
    s = _s()
    if not slug or "/" in slug or "\\" in slug or not slug.startswith("tut_"):
        return None
    d = (s.out_root / slug).resolve()
    try:
        d.relative_to(s.out_root.resolve())
    except ValueError:
        return None
    return d


def _videos(limit: int = 60) -> list[dict]:
    s = _s()
    if not s.out_root.exists():
        return []
    out = []
    for d in sorted((p for p in s.out_root.iterdir() if p.is_dir() and p.name.startswith("tut_")),
                    key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        man = read_json(d / "manifest.json", default={}) or {}
        lesson = read_json(d / "lesson.json", default={}) or {}
        seo = read_json(d / "seo.json", default={}) or {}
        held = read_json(d / "held_for_review.json", default=None)
        prog = read_json(d / "progress.json", default={}) or {}
        vid = (d / "uploaded.txt").read_text().strip() if (d / "uploaded.txt").exists() else None
        out.append({
            "slug": d.name, "title": seo.get("title") or lesson.get("title") or d.name,
            "topic": lesson.get("topic"), "language": lesson.get("language"), "level": lesson.get("level"),
            "minutes": man.get("minutes"), "resolution": man.get("resolution"), "segments": man.get("segments"),
            "planned_by": man.get("planned_by") or lesson.get("planned_by"), "video_id": vid,
            "has_video": (d / "video.mp4").exists(), "rejected": (d / "rejected.json").exists(),
            "held_reasons": (held or {}).get("reasons") if held else None, "run_state": prog.get("state"),
            "uploading": d.name in _uploading,
            "upload_error": (d / "last_upload_error.txt").read_text(encoding="utf-8", errors="replace").strip()
            if (d / "last_upload_error.txt").exists() and not vid else None,
            "thumbnail": f"/output_tutorial/{d.name}/thumbnail.jpg" if (d / "thumbnail.jpg").exists() else None,
            "video_url": f"/output_tutorial/{d.name}/video.mp4" if (d / "video.mp4").exists() else None,
            "outline": [{"kind": sg["kind"], "heading": sg.get("heading")} for sg in lesson.get("segments", [])],
            # videos made before the role-play style have no field: they are classic narration
            "video_style": man.get("video_style") or lesson.get("video_style") or "slides",
            "characters": man.get("characters") or {},
        })
    return out


def _elevenlabs_state() -> dict:
    """Is the optional ElevenLabs voice provider usable? The check calls ElevenLabs, so it is repeated
    at most every 10 minutes (never without a key)."""
    import hashlib
    from tutorial import voice as tts
    key = tts.elevenlabs_key()
    if not key:
        return {"key": False, "ready": False, "reason": "ELEVENLABS_API_KEY is not set — the free Microsoft voices are used"}
    fp = hashlib.sha256(key.encode()).hexdigest()[:16]
    hit = _el_check.get(fp)
    if hit is None or time.time() - hit[0] > 600:
        ready, reason = tts.elevenlabs_ready()
        hit = _el_check[fp] = (time.time(), ready, reason)
    return {"key": True, "ready": hit[1], "reason": hit[2]}


def _character_preview(key: tuple) -> bytes:
    """Both characters as one PNG (Mentor talking, Learner listening), built once per name/colour/language."""
    if key not in _previews:
        from tutorial import characters, slides
        lang, accent, mentor, learner = key
        stage = characters.RolePlayStage(slides.Theme(1280, 720, lang, accent, ""), mentor, learner)
        buf = io.BytesIO()
        stage.preview("explaining", "curious").save(buf, "PNG", optimize=True)
        if len(_previews) >= 16:
            _previews.pop(next(iter(_previews)))
        _previews[key] = buf.getvalue()
    return _previews[key]


@router.get("/api/tutorial/status")
async def tutorial_status() -> JSONResponse:
    import channels
    import runcontrol
    from tutorial import settings as ts
    s = _s()
    from meditation.director import claude_status
    ok, why = claude_status()
    return JSONResponse({
        "settings": ts.as_dict(s), "problems": s.validate(),
        "channel": channels.channel_title("main"), "channel_connected": channels.is_connected("main"),
        "claude": {"ok": ok, "reason": why, "model": s.claude_model},
        "pexels": bool(os.environ.get("PEXELS_API_KEY")),
        "elevenlabs": _elevenlabs_state(),
        "current_run": read_json(s.out_root / "_current_run.json", default=None),
        "running": _proc["running"] or bool(runcontrol.lock_holder(runcontrol.TUTORIAL_LOCK_FILE)),
        "log_tail": list(_proc["log"])[-150:],
        "videos": await asyncio.to_thread(_videos),
    })


@router.get("/api/tutorial/characters/preview.png")
async def tutorial_characters_preview(request: Request) -> Response:
    """The two characters with the given (or saved) names, so the dashboard can show them before a video is made."""
    q = request.query_params
    from tutorial import settings as ts
    s = _s()
    lang = q.get("lang") if q.get("lang") in ("en", "bn") else s.language
    accent = q.get("accent", "") if re.fullmatch(r"#[0-9a-fA-F]{6}", q.get("accent") or "") else s.accent_color
    names = [ts.safe_name(q.get(role) or getattr(s, f"{role}_name")) or getattr(s, f"{role}_name")
             for role in ("mentor", "learner")]
    key = (lang, accent.lower(), *names)
    try:
        png = await asyncio.to_thread(_character_preview, key)
    except Exception as exc:
        return JSONResponse({"error": f"preview failed: {type(exc).__name__}"}, status_code=500)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/api/tutorial/settings")
async def tutorial_settings(request: Request) -> JSONResponse:
    from tutorial import settings as ts
    body = await request.json()
    s = ts.save(body if isinstance(body, dict) else {})
    return JSONResponse({"ok": not s.validate(), "problems": s.validate(), "settings": ts.as_dict(s)})


async def _run_task(topic: str | None, language: str | None, minutes: float | None, dry_run: bool) -> None:
    _proc["running"] = True
    _proc["log"].clear()
    try:
        cmd = [sys.executable, "-u", "-m", "tutorial", "run"]
        if topic:
            cmd += ["--topic", topic]
        if language:
            cmd += ["--lang", language]
        if minutes:
            cmd += ["--minutes", str(minutes)]
        if dry_run:
            cmd.append("--dry-run")
        await _core._broadcast({"type": "log", "level": "INFO", "text": "🎓 Tutorial run started"})
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, cwd=str(_core.BASE))
        async for raw in proc.stdout:  # type: ignore[union-attr]
            text = raw.decode("utf-8", errors="replace").rstrip()
            if text:
                level = "ERROR" if "[ERROR]" in text else ("WARNING" if "[WARNING]" in text else "INFO")
                _proc["log"].append({"level": level, "text": text})
                await _core._broadcast({"type": "tutorial_log", "level": level, "text": text})
        await proc.wait()
        await _core._broadcast({"type": "tutorial_end", "exit_code": proc.returncode})
    finally:
        _proc["running"] = False


@router.post("/api/tutorial/run")
async def tutorial_run(request: Request) -> JSONResponse:
    import runcontrol
    try:
        body = await request.json()
    except Exception:
        body = {}
    if _proc["running"] or runcontrol.lock_holder(runcontrol.TUTORIAL_LOCK_FILE):
        return JSONResponse({"error": "a tutorial is already being made"}, status_code=409)
    lang = body.get("language") if body.get("language") in ("en", "bn") else None
    try:
        minutes = float(body["minutes"]) if body.get("minutes") else None
    except (TypeError, ValueError):
        return JSONResponse({"error": "minutes must be a number"}, status_code=400)
    topic = str(body.get("topic") or "").strip()[:200] or None
    _proc["running"] = True
    asyncio.create_task(_run_task(topic, lang, minutes, bool(body.get("dry_run"))))
    return JSONResponse({"status": "started"})


@router.post("/api/tutorial/stop")
async def tutorial_stop() -> JSONResponse:
    import runcontrol
    runcontrol.request_stop(runcontrol.TUTORIAL_STOP_FILE)
    return JSONResponse({"status": "stop_requested"})


@router.post("/api/tutorial/{slug}/approve")
async def tutorial_approve(slug: str) -> JSONResponse:
    import channels
    d = _safe_dir(slug)
    if d is None or not (d / "video.mp4").exists() or not (d / "seo.json").exists():
        return JSONResponse({"error": "video not found or not finished yet"}, status_code=404)
    if (d / "uploaded.txt").exists():
        return JSONResponse({"status": "already_uploaded", "video_id": (d / "uploaded.txt").read_text().strip()})
    if slug in _uploading:
        return JSONResponse({"error": "this video is already uploading"}, status_code=409)
    if not channels.is_connected("main"):
        return JSONResponse({"error": "No channel is assigned to the main pipeline — Account page → YouTube channels"},
                            status_code=409)
    _uploading.add(slug)
    (d / "last_upload_error.txt").unlink(missing_ok=True)

    async def _task() -> None:
        from tutorial.pipeline import upload
        try:
            seo = json.loads((d / "seo.json").read_text(encoding="utf-8"))
            vid = await asyncio.to_thread(upload, d / "video.mp4", d / "thumbnail.jpg", seo, d, _s(), True)
            held = d / "held_for_review.json"
            if held.exists():
                held.replace(d / "approved_for_review.json")
            await _core._broadcast({"type": "tutorial_upload", "slug": slug, "ok": True, "video_id": vid})
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
            (d / "last_upload_error.txt").write_text(msg, encoding="utf-8")
            await _core._broadcast({"type": "tutorial_upload", "slug": slug, "ok": False, "error": msg})
        finally:
            _uploading.discard(slug)

    asyncio.create_task(_task())
    return JSONResponse({"status": "upload_started"})


@router.post("/api/tutorial/{slug}/reject")
async def tutorial_reject(slug: str) -> JSONResponse:
    d = _safe_dir(slug)
    if d is None or not d.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    atomic_write_json(d / "rejected.json", {"rejected": True, "at": datetime.now().isoformat()})
    return JSONResponse({"ok": True})


@router.get("/api/tutorial/{slug}/upload-kit")
async def tutorial_upload_kit(slug: str) -> JSONResponse:
    import channels
    from upload import sanitize_metadata
    d = _safe_dir(slug)
    if d is None or not (d / "video.mp4").exists() or not (d / "seo.json").exists():
        return JSONResponse({"error": "video not found or not finished yet"}, status_code=404)
    seo = json.loads((d / "seo.json").read_text(encoding="utf-8"))
    title, description, tags = sanitize_metadata(seo["title"], seo.get("description", ""), seo.get("tags", []))
    cid = channels.resolve("main")
    return JSONResponse({
        "slug": slug, "kind": "tutorial", "title": title, "description": description, "tags": ", ".join(tags),
        "folder": str(d), "size_gb": round((d / "video.mp4").stat().st_size / 1e9, 2),
        "thumbnail_url": f"/output_tutorial/{d.name}/thumbnail.jpg" if (d / "thumbnail.jpg").exists() else None,
        "category": "Education", "channel": channels.channel_title("main"), "channel_id": cid,
        "upload_url": f"https://studio.youtube.com/channel/{cid}/videos/upload?d=ud" if cid else "https://www.youtube.com/upload",
    })


@router.post("/api/tutorial/{slug}/open-folder")
async def tutorial_open_folder(slug: str) -> JSONResponse:
    d = _safe_dir(slug)
    if d is None or not d.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        if sys.platform == "win32":
            os.startfile(str(d))                                   # noqa: S606 — our own output folder
        else:
            import subprocess
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(d)])
    except Exception as exc:
        return JSONResponse({"error": str(exc), "folder": str(d)}, status_code=500)
    return JSONResponse({"ok": True, "folder": str(d)})


@router.post("/api/tutorial/{slug}/mark-uploaded")
async def tutorial_mark_uploaded(slug: str, request: Request) -> JSONResponse:
    from web.meditation import _YT_ID
    d = _safe_dir(slug)
    if d is None or not (d / "video.mp4").exists():
        return JSONResponse({"error": "video not found"}, status_code=404)
    body = await request.json()
    m = _YT_ID.search(str((body or {}).get("url", "")).strip())
    if not m:
        return JSONResponse({"error": "paste the YouTube link of the uploaded video"}, status_code=400)
    vid = m.group(1) or m.group(2)
    (d / "uploaded.txt").write_text(vid, encoding="utf-8")
    held = d / "held_for_review.json"
    if held.exists():
        held.replace(d / "approved_for_review.json")
    return JSONResponse({"ok": True, "video_id": vid})
