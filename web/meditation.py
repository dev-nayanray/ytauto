"""Meditation channel: run/stop, status, settings, review (approve/reject), channel connect, schedule.

The pipeline runs as a subprocess (python -m meditation) whose log is streamed
to the dashboard websocket, exactly like the main pipeline — a 60-minute
render can take a while and must never block the web server.
"""
import asyncio
import json
import os
import sys
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from jsonio import atomic_write_json, read_json
from web import core as _core

router = APIRouter()

_proc: dict[str, Any] = {"running": False, "log": deque(maxlen=300)}
_CHANNEL_FILE = _core.BASE / "data" / "meditation_channel.json"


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
    try:
        from meditation import music_ai
        costs = music_ai.video_costs()
    except Exception:
        costs = {}
    out = []
    for d in sorted((p for p in s.out_root.iterdir() if p.is_dir() and p.name.startswith("med_")),
                    key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        seo = read_json(d / "seo.json", default={}) or {}
        man = read_json(d / "manifest.json", default={}) or {}
        held = read_json(d / "held_for_review.json", default=None)
        vid = (d / "uploaded.txt").read_text().strip() if (d / "uploaded.txt").exists() else None
        st = states.get(d.name, {})
        plan = read_json(d / "plan.json", default={}) or {}
        prog = read_json(d / "progress.json", default={}) or {}
        scene_dir = d / "work" / "scenes"
        foot_dir = d / "work" / "footage"
        previews = (sorted(foot_dir.glob("*_loop_*.jpg"))[:6] if foot_dir.exists() else []) or                    (sorted(scene_dir.glob("*.jpg"))[:6] if scene_dir.exists() else [])
        out.append({
            "slug": d.name, "title": seo.get("title") or d.name, "theme": man.get("theme"),
            "minutes": man.get("minutes") or seo.get("minutes"), "video_id": vid,
            "state": st.get("state"), "last_error": st.get("last_error"),
            "held_reasons": (held or {}).get("reasons") if held else None,
            "rejected": (d / "rejected.json").exists(),
            "uploading": d.name in _uploading,
            "upload_error": ((d / "last_upload_error.txt").read_text(encoding="utf-8", errors="replace").strip()
                             if (d / "last_upload_error.txt").exists() and not vid else None),
            "publish_at": (d / "publish_at.txt").read_text().strip() if (d / "publish_at.txt").exists() else None,
            "thumbnail": f"/output_meditation/{d.name}/thumbnail.jpg" if (d / "thumbnail.jpg").exists() else None,
            "has_video": (d / "video.mp4").exists(),
            "has_short": (d / "short.mp4").exists(),
            "short_url": f"/output_meditation/{d.name}/short.mp4" if (d / "short.mp4").exists() else None,
            "image_sources": sorted(set(man.get("image_sources") or [])),
            "format_style": man.get("format_style") or seo.get("format_style"),
            "thumbnail_style": man.get("thumbnail_style"),
            "playlist": man.get("playlist") or seo.get("playlist"),
            "sfx_stems": man.get("sfx_stems") or [],
            "music_provider": man.get("music_provider"),
            "vision_scores": man.get("vision_scores") or {},
            "resolution": man.get("resolution") or (f"{man['height']}p" if man.get("height") else None),
            "video_url": f"/output_meditation/{d.name}/video.mp4" if (d / "video.mp4").exists() else None,
            "angle": (plan.get("concept") or {}).get("angle") or man.get("angle"),
            "trend_notes": (plan.get("concept") or {}).get("trend_notes"),
            "scenes": (plan.get("plan") or {}).get("scenes") or man.get("scenes") or [],
            "chapters": (plan.get("plan") or {}).get("chapters") or [],
            "creative_notes": (plan.get("plan") or {}).get("creative_notes"),
            "planned_by": man.get("planned_by") or {"research": plan.get("concept_by"),
                                                    "script": plan.get("plan_by"),
                                                    "seo": seo.get("written_by")},
            "previews": [f"/output_meditation/{d.name}/work/{p.parent.name}/{p.name}" for p in previews],
            "run_state": prog.get("state"),
            "description": seo.get("description"),
            "tags": seo.get("tags") or [],
            "seo_score": seo.get("seo_score"),
            "seo_missing": [c.get("label") for c in seo.get("seo_checks") or [] if not c.get("ok")],
            "script_review": (plan.get("plan") or {}).get("review"),
            "thumbnail_variants": [f"/output_meditation/{d.name}/{p.name}" for p in sorted(d.glob("thumbnail_v[0-9].jpg"))],
            "thumbnail_pick": man.get("thumbnail_pick"),
            "quality": (read_json(d / "quality_report.json", default={}) or {}).get("summary"),
            "place": (plan.get("plan") or {}).get("place"),
            "music_brief": man.get("music_brief") or ((plan.get("plan") or {}).get("music") or {}).get("brief"),
            "ai_music": {k: v for k, v in (man.get("ai_music") or {}).items() if k != "brief"},
            "cost": costs.get(d.name),
        })
    return out


def _music_costs(s) -> dict:
    try:
        from meditation import music_ai
        return {"estimate": music_ai.estimate(s), "library": music_ai.library_summary(s),
                "elevenlabs": bool(music_ai.api_key())}
    except Exception as exc:
        return {"error": str(exc)}


@router.get("/api/meditation/status")
async def meditation_status() -> JSONResponse:
    import os
    import runcontrol
    from meditation import settings as med_settings
    from meditation.music import MUSIC_CATEGORIES, SFX_STEMS, library_tracks, sfx_tracks
    from meditation.quran import CURATED_SURAHS, RECITERS
    from meditation.themes import THEMES
    s = _s()
    ai = "openai" if os.environ.get("OPENAI_API_KEY") else ("stability" if os.environ.get("STABILITY_API_KEY") else None)
    from meditation.director import claude_status
    claude_ok, claude_why = claude_status(s)
    current = read_json(s.out_root / "_current_run.json", default=None)
    vault_cnt = sum(1 for _ in s.footage_vault_path.rglob("*.mp4")) if s.footage_vault_path.exists() else 0
    sfx_found = sfx_tracks(s.sfx_path)
    music_cats = {c: len(library_tracks(s.music_path, [c])) for c in MUSIC_CATEGORIES}
    return JSONResponse({
        "settings": med_settings.as_dict(s),
        "problems": s.validate(),
        "themes": {k: {"label": v["label"], "purpose": v["purpose"], "format_style": v.get("format_style"),
                       "playlist": v.get("playlist")} for k, v in THEMES.items()},
        "format_styles": list(med_settings.FORMAT_STYLES),
        "thumbnail_styles": list(med_settings.THUMBNAIL_STYLES),
        "music_providers": list(med_settings.MUSIC_PROVIDERS),
        "quran_reciters": RECITERS,
        "quran_surahs": [{"number": n, "name": nm, "english": en} for n, nm, en in CURATED_SURAHS],
        "channel_connected": s.token_path.exists(),
        "channel": __import__("channels").channel_title("meditation"),
        "claude": {"ok": claude_ok, "reason": claude_why, "model": s.claude_model},
        "client_secrets": _client_secrets_status(),
        "youtube_trends": bool(os.environ.get("YOUTUBE_API_KEY")),
        "current_run": current,
        "log_tail": list(_proc["log"])[-150:],
        "running": _proc["running"] or bool(runcontrol.lock_holder(runcontrol.MEDITATION_LOCK_FILE)),
        "library_tracks": [p.name for p in library_tracks(s.music_path)][:200],
        "music_categories": music_cats,
        "sfx_stems": {st: len(sfx_found.get(st, [])) for st in SFX_STEMS},
        "footage_vault_count": vault_cnt,
        "ai_provider": ai,
        "pexels": bool(os.environ.get("PEXELS_API_KEY")),
        "pixabay": bool(os.environ.get("PIXABAY_API_KEY")),
        "freesound": bool(os.environ.get("FREESOUND_API_KEY")),
        "music_costs": await asyncio.to_thread(_music_costs, s),
        "disk_free_gb": round(__import__("meditation.pipeline", fromlist=["free_gb"]).free_gb(s.out_root), 1),
        "typical_mbps": __import__("meditation.pipeline", fromlist=["TYPICAL_MBPS"]).TYPICAL_MBPS,
        "schedule": _schedule_view(),
        "videos": await asyncio.to_thread(_videos),
    })


@router.post("/api/meditation/init-libraries")
async def meditation_init_libraries() -> JSONResponse:
    """Create categorized music/, sfx/, and footage_library/ directories with README guides."""
    from meditation import music as med_music
    from meditation.themes import THEMES
    s = _s()
    med_music.ensure_library_dirs(s)
    (s.footage_vault_path / "all").mkdir(parents=True, exist_ok=True)
    for k in THEMES:
        (s.footage_vault_path / k).mkdir(parents=True, exist_ok=True)
    readme = s.footage_vault_path / "README.txt"
    if not readme.exists():
        readme.write_text(
            "Drop your own curated 4K/1080p landscape MP4 clips into matching theme folders (or all/).\n"
            "Local vault clips are prioritized ahead of Pexels/Pixabay automatically.\n",
            encoding="utf-8",
        )
    return JSONResponse({
        "ok": True,
        "music_dir": str(s.music_path),
        "sfx_dir": str(s.sfx_path),
        "footage_vault_dir": str(s.footage_vault_path),
    })


@router.get("/api/meditation/cost-estimate")
async def meditation_cost_estimate(minutes: float | None = None) -> JSONResponse:
    """What the next video will probably cost (Claude + Vision + music + nature sounds) and a 30-day forecast."""
    from meditation import music_ai
    s = _s()
    est = await asyncio.to_thread(music_ai.estimate, s, minutes)
    return JSONResponse(est)


@router.post("/api/meditation/audio-import")
async def meditation_audio_import(request: Request) -> JSONResponse:
    """Add your own royalty-free / CC0 recording to sfx/<stem>/ or music/<category>/ after a quality check."""
    from meditation import music_ai
    from meditation.music import AUDIO_EXTS, MUSIC_CATEGORIES, SFX_STEMS
    s = _s()
    try:
        form = await request.form()
    except Exception as exc:
        return JSONResponse({"error": f"send the file as a form upload ({exc})"}, status_code=400)
    folder = str(form.get("folder") or "")
    up = form.get("file")
    if folder in SFX_STEMS:
        dest_dir = s.sfx_path / folder
    elif folder in MUSIC_CATEGORIES:
        dest_dir = s.music_path / folder
    else:
        return JSONResponse({"error": "folder must be a nature sound or a music category"}, status_code=400)
    name = Path(str(getattr(up, "filename", "") or "")).name
    if not up or not hasattr(up, "read") or Path(name).suffix.lower() not in AUDIO_EXTS:
        return JSONResponse({"error": "choose an audio file (" + ", ".join(sorted(AUDIO_EXTS)) + ")"}, status_code=400)
    data = await up.read()
    if not 20_000 <= len(data) <= 300_000_000:
        return JSONResponse({"error": "the file must be between 20 KB and 300 MB"}, status_code=400)
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)[:120]
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe
    dest.write_bytes(data)
    q = await asyncio.to_thread(music_ai.check_track, dest)
    bad = [p for p in q.get("problems") or [] if folder not in SFX_STEMS or "repeated" not in p]
    if bad:
        dest.unlink(missing_ok=True)
        return JSONResponse({"error": "rejected by the quality check: " + "; ".join(bad), "quality": q},
                            status_code=400)
    return JSONResponse({"ok": True, "saved": str(dest.relative_to(dest_dir.parent.parent)), "quality": q})


@router.post("/api/meditation/storyboard")
async def meditation_storyboard(request: Request) -> JSONResponse:
    """
    Fast pre-render storyboard preview: plans the concept/script and screens candidate
    footage previews (no large video downloads or encoding) so you can inspect visual
    quality & audio assets before committing to a multi-hour 4K render.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    s = _s()
    theme = (body or {}).get("theme") or None
    minutes = s.clamp_minutes(float(body["minutes"]) if (body or {}).get("minutes") else None)
    from meditation.themes import THEMES
    if theme and theme not in THEMES:
        return JSONResponse({"error": f"unknown theme {theme}"}, status_code=400)

    def _build() -> dict:
        import requests
        from meditation import director, footage, music, pipeline
        recent = pipeline._recent_videos(s.out_root)
        concept, c_by = director.research(s, recent, "med_storyboard", theme=theme, minutes=minutes)
        plan, p_by = director.write_script(concept, minutes, s, "med_storyboard")
        th = THEMES[concept["theme"]]
        assets = music.available_assets(s, th)
        pkey, pbkey = footage.api_key(), footage.pixabay_api_key()
        sess = requests.Session()
        scene_previews = []
        for sc in plan["scenes"][:6]:
            q = sc.get("footage_query") or (th.get("footage") or [""])[0]
            cand_out = None
            if q and (pkey or pbkey):
                cands = footage._search_all_sources(q, s.width, s.height, pkey, pbkey, s.footage_vault_path,
                                                    concept["theme"], sess)
                for c in cands[:4]:
                    ok, score, reason = footage.evaluate_candidate(c, q, th, s=s, session=sess)
                    if ok:
                        cand_out = {
                            "id": c.get("id"), "source": c.get("source"), "query": q,
                            "image": c.get("image"), "width": c.get("width"), "height": c.get("height"),
                            "duration": c.get("duration"), "score": score, "reason": reason,
                        }
                        break
            scene_previews.append({
                "scene": sc.get("scene"), "variant": sc.get("variant"),
                "query": q, "candidate": cand_out,
            })
        return {
            "ok": True, "theme": concept["theme"], "format_style": plan.get("format_style"),
            "playlist": th.get("playlist"), "minutes": minutes,
            "estimated_gb": round(pipeline.estimate_video_gb(s.resolution, minutes), 2),
            "concept": concept, "planned_by": {"research": c_by, "script": p_by},
            "thumbnail_text": plan.get("thumbnail_text"), "thumbnail_sub": plan.get("thumbnail_sub"),
            "assets": assets, "scenes": scene_previews,
        }

    try:
        res = await asyncio.to_thread(_build)
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@router.post("/api/meditation/{slug}/seo-fix")
async def meditation_seo_fix(slug: str) -> JSONResponse:
    """Re-score a video's title/description/tags and repair them to 100 (saved to seo.json). An uploaded
    video is not changed on YouTube: its new text is in the upload kit to paste into YouTube Studio."""
    d = _safe_dir(slug)
    if d is None or not d.exists():
        return JSONResponse({"error": "video not found"}, status_code=404)
    from meditation import director, seo as med_seo
    s = _s()
    try:
        res = await asyncio.to_thread(med_seo.rescore_video, d, s, director.claude_status(s)[0])
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    res["uploaded"] = (d / "uploaded.txt").exists()
    return JSONResponse({"ok": True, **res})


@router.post("/api/meditation/{slug}/use-thumbnail")
async def meditation_use_thumbnail(slug: str, request: Request) -> JSONResponse:
    """Make one of the video's thumbnail designs (thumbnail_v1..3.jpg) its thumbnail."""
    import re as _re
    import shutil
    d = _safe_dir(slug)
    if d is None or not d.exists():
        return JSONResponse({"error": "video not found"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = str((body or {}).get("file") or "")
    if not _re.fullmatch(r"thumbnail_v[0-9]\.jpg", name) or not (d / name).exists():
        return JSONResponse({"error": "unknown thumbnail design"}, status_code=400)
    shutil.copyfile(d / name, d / "thumbnail.jpg")
    man = read_json(d / "manifest.json", default={}) or {}
    man["thumbnail_pick"] = {**(man.get("thumbnail_pick") or {}), "file": name, "reason": "chosen by you"}
    atomic_write_json(d / "manifest.json", man)
    return JSONResponse({"ok": True, "uploaded": (d / "uploaded.txt").exists(),
                         "thumbnail": f"/output_meditation/{d.name}/thumbnail.jpg?v={int(datetime.now().timestamp())}"})


@router.post("/api/meditation/{slug}/regenerate-thumbnail")
async def meditation_regenerate_thumbnail(slug: str, request: Request) -> JSONResponse:
    """Instantly restyle an existing video's thumbnail using any competitor template."""
    d = _safe_dir(slug)
    if d is None or not d.exists():
        return JSONResponse({"error": "video not found"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    from meditation import seo as med_seo, thumbnail as med_thumb
    from meditation.themes import THEMES
    man = read_json(d / "manifest.json", default={}) or {}
    plan = read_json(d / "plan.json", default={}) or {}
    th = THEMES.get(man.get("theme") or "", {})
    foot_dir = d / "work" / "footage"
    scene_dir = d / "work" / "scenes"
    previews = (sorted(foot_dir.glob("*_loop_*.jpg")) if foot_dir.exists() else []) or \
               (sorted(scene_dir.glob("*.jpg")) if scene_dir.exists() else [])
    if not previews:
        return JSONResponse({"error": "no scene preview frames found for this video"}, status_code=400)
    style = str((body or {}).get("style") or th.get("thumbnail_style") or "cozy_ambience")
    label = str((body or {}).get("label") or (plan.get("plan") or {}).get("thumbnail_text") or th.get("label") or "RELAXING")
    minutes = float(man.get("minutes") or 60)
    sub = str((body or {}).get("sub") or (plan.get("plan") or {}).get("thumbnail_sub") or med_seo.length_label(minutes))
    badge = str((body or {}).get("badge") or med_seo.length_label(minutes).upper())
    await asyncio.to_thread(
        med_thumb.make_thumbnail, previews, label, sub, d / "thumbnail.jpg",
        style=style, mood=th.get("mood", "day"), scores=man.get("vision_scores") or {}, badge=badge,
    )
    man["thumbnail_style"] = style
    atomic_write_json(d / "manifest.json", man)
    return JSONResponse({"ok": True, "style": style, "thumbnail": f"/output_meditation/{d.name}/thumbnail.jpg?v={int(datetime.now().timestamp())}"})


@router.post("/api/meditation/settings")
async def meditation_settings_save(request: Request) -> JSONResponse:
    from meditation import settings as med_settings
    body = await request.json()
    s = med_settings.save(body if isinstance(body, dict) else {})
    return JSONResponse({"ok": not s.validate(), "problems": s.validate(), "settings": med_settings.as_dict(s)})


async def _run_task(count: int, minutes: float | None, theme: str | None, dry_run: bool,
                    brief: dict | None = None) -> None:
    _proc["running"] = True
    _proc["log"].clear()
    try:
        cmd = [sys.executable, "-u", "-m", "meditation", "run", "--count", str(count)]
        if minutes:
            cmd += ["--minutes", str(minutes)]
        if theme:
            cmd += ["--theme", theme]
        if dry_run:
            cmd.append("--dry-run")
        if brief:
            if brief.get("text"):
                cmd += ["--custom-theme", brief["text"]]
            if brief.get("mood"):
                cmd += ["--mood", brief["mood"]]
            if brief.get("purpose"):
                cmd += ["--purpose", brief["purpose"]]
            if brief.get("clips"):
                cmd += ["--clips", str(brief["clips"])]
        await _core._broadcast({"type": "log", "level": "INFO", "text": f"🧘 Meditation run started ({count} video(s))"})
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, cwd=str(_core.BASE))
        async for raw in proc.stdout:  # type: ignore[union-attr]
            text = raw.decode("utf-8", errors="replace").rstrip()
            if text:
                level = "ERROR" if "[ERROR]" in text else ("WARNING" if "[WARNING]" in text else "INFO")
                _proc["log"].append({"level": level, "text": text})
                await _core._broadcast({"type": "log", "level": level, "text": f"[meditation] {text}"})
                await _core._broadcast({"type": "meditation_log", "level": level, "text": text})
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
    from meditation.custom import clean_brief
    try:
        brief = clean_brief({"text": body.get("custom_theme"), "mood": body.get("mood"),
                             "purpose": body.get("purpose"), "clips": body.get("clips")})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    _proc["running"] = True
    asyncio.create_task(_run_task(count, minutes, theme, bool(body.get("dry_run")), brief))
    return JSONResponse({"status": "started", "count": count})


@router.post("/api/meditation/stop")
async def meditation_stop() -> JSONResponse:
    import runcontrol
    runcontrol.request_stop(runcontrol.MEDITATION_STOP_FILE)
    await _core._broadcast({"type": "log", "level": "WARNING",
                            "text": "[meditation] Stop requested — finishing the current segment, resume later by running again"})
    return JSONResponse({"status": "stop_requested"})


_connecting = {"busy": False}


@router.post("/api/meditation/connect")
async def meditation_connect() -> JSONResponse:
    """Open the Google login on this PC, add the picked channel and make Meditation upload to it."""
    import channels
    sec = _client_secrets_status()
    if not sec["ok"]:
        return JSONResponse({"ok": False, "error": sec["message"]}, status_code=400)
    if _connecting["busy"]:
        return JSONResponse({"ok": False, "error": "A Google login is already open — finish it in your browser "
                                                   "(or wait up to 3 minutes for it to expire), then try again."},
                            status_code=409)
    _connecting["busy"] = True
    try:
        result = await asyncio.to_thread(channels.connect_new, "meditation", False)
        title = result["title"]
    except Exception as exc:
        msg = str(exc) or type(exc).__name__
        if sec.get("needs_redirect_setup") and ("mismatch" in msg or "authorization_response" in msg
                                                 or "NoneType" in msg or "timed out" in msg.lower()):
            msg = (f"Google did not send the login back (redirect_uri_mismatch). Open {sec.get('console_url')} , "
                   f"add exactly {sec.get('redirect_uri')} (with the / at the end) under 'Authorized redirect URIs', "
                   "Save, wait ~5 minutes, then press Connect channel again.")
        elif type(exc).__name__ == "LoginPortBusy":
            pass                                   # already says which port and what to do
        elif "Address already in use" in msg or "10048" in msg:
            msg = "The Google login port is busy (another login window still open?). Close it and try again."
        elif "access_denied" in msg or "403" in msg:
            msg += (" - In Google Cloud Console > OAuth consent screen, add your Google account under "
                    "'Test users' (or publish the app), then try again.")
        return JSONResponse({"ok": False, "error": msg}, status_code=500)
    finally:
        _connecting["busy"] = False
    return JSONResponse({"ok": True, "channel": title})


def _client_secrets_status() -> dict:
    from config import YOUTUBE_CLIENT_SECRETS
    from upload import WEB_CLIENT_REDIRECT, oauth_client_info
    p = YOUTUBE_CLIENT_SECRETS
    if not p.exists():
        return {"ok": False, "present": False, "path": p.name, "kind": None,
                "message": f"{p.name} is missing. Create an OAuth client in Google Cloud Console "
                           "(APIs & Services > Credentials), download the JSON and upload it here."}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "present": True, "path": p.name, "kind": None, "message": f"{p.name} is not valid JSON"}
    info = oauth_client_info(data)
    return {"ok": info["ok"], "present": True, "path": p.name, "kind": info["kind"], "message": info["message"],
            "needs_redirect_setup": info.get("needs_redirect_setup", False),
            "console_url": info.get("console_url"), "redirect_uri": WEB_CLIENT_REDIRECT}


@router.post("/api/meditation/client-secrets")
async def meditation_client_secrets(request: Request) -> JSONResponse:
    """Save the Google OAuth client JSON (Desktop app, or Web app with a localhost redirect URI)."""
    from config import YOUTUBE_CLIENT_SECRETS
    from upload import oauth_client_info
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "send the downloaded JSON file"}, status_code=400)
    info = oauth_client_info(body)
    if not info["ok"]:
        return JSONResponse({"ok": False, "error": info["message"]}, status_code=400)
    atomic_write_json(YOUTUBE_CLIENT_SECRETS, body)
    return JSONResponse({"ok": True, "status": _client_secrets_status()})


_uploading: set[str] = set()


@router.post("/api/meditation/{slug}/approve")
async def meditation_approve(slug: str) -> JSONResponse:
    d = _safe_dir(slug)
    if d is None or not (d / "video.mp4").exists() or not (d / "seo.json").exists():
        return JSONResponse({"error": "video not found or not finished yet"}, status_code=404)
    if (d / "uploaded.txt").exists():
        return JSONResponse({"status": "already_uploaded",
                             "video_id": (d / "uploaded.txt").read_text(encoding="utf-8").strip()})
    if slug in _uploading:
        return JSONResponse({"error": "this video is already uploading"}, status_code=409)
    if (d / "rejected.json").exists():
        return JSONResponse({"error": "this video was rejected — it can't be uploaded"}, status_code=409)
    s = _s()
    if not s.token_path.exists():
        sec = _client_secrets_status()
        step = "upload client_secrets.json (step 2), then " if not sec["ok"] else ""
        return JSONResponse({"error": f"Meditation channel is not connected — {step}press "
                                      "'Connect channel' (step 3) in Setup above."}, status_code=409)
    try:
        json.loads((d / "seo.json").read_text(encoding="utf-8"))["title"]
    except Exception:
        return JSONResponse({"error": "seo.json is missing a title — regenerate this video"}, status_code=400)

    _uploading.add(slug)
    (d / "last_upload_error.txt").unlink(missing_ok=True)

    async def _task() -> None:
        from meditation.publish import upload_meditation
        try:
            await _core._broadcast({"type": "log", "level": "INFO", "text": f"[meditation] Uploading {slug}…"})
            meta = json.loads((d / "seo.json").read_text(encoding="utf-8"))
            vid = await asyncio.to_thread(upload_meditation, d / "video.mp4", d / "thumbnail.jpg",
                                          meta, d, _s(), True)
            held = d / "held_for_review.json"
            if held.exists():
                held.rename(d / "approved_for_review.json")
            try:
                import db as _db
                pa = d / "publish_at.txt"
                _db.set_video_state(slug, "scheduled", video_id=vid,
                                    publish_at=pa.read_text().strip() if pa.exists() else None)
            except Exception:
                pass
            await _core._broadcast({"type": "log", "level": "INFO", "text": f"[meditation] Uploaded {slug} → https://youtu.be/{vid}"})
            await _core._broadcast({"type": "meditation_upload", "slug": slug, "ok": True, "video_id": vid})
        except BaseException as exc:
            msg = str(exc) or type(exc).__name__
            if "invalid_grant" in msg or "Token has been expired or revoked" in msg:
                msg = "The channel login expired — press 'Disconnect' then 'Connect channel' again."
            elif "quotaExceeded" in msg:
                msg = "YouTube daily upload quota is used up — try again tomorrow."
            elif "uploadLimitExceeded" in msg:
                msg = "YouTube's upload limit for this channel was reached — try again in 24 hours."
            (d / "last_upload_error.txt").write_text(msg, encoding="utf-8")
            await _core._broadcast({"type": "log", "level": "ERROR", "text": f"[meditation] Upload failed: {msg}"})
            await _core._broadcast({"type": "meditation_upload", "slug": slug, "ok": False, "error": msg})
            if not isinstance(exc, Exception):
                raise
        finally:
            _uploading.discard(slug)

    asyncio.create_task(_task())
    return JSONResponse({"status": "upload_started"})


@router.post("/api/meditation/disconnect")
async def meditation_disconnect() -> JSONResponse:
    """Stop Meditation from uploading to its channel (the channel stays connected on the Account page)."""
    import channels
    await asyncio.to_thread(channels.assign, "meditation", None)
    return JSONResponse({"ok": True})


@router.get("/api/meditation/{slug}/upload-kit")
async def meditation_upload_kit(slug: str) -> JSONResponse:
    """Everything needed to upload a finished video by hand in YouTube Studio."""
    import channels
    d = _safe_dir(slug)
    if d is None or not (d / "video.mp4").exists() or not (d / "seo.json").exists():
        return JSONResponse({"error": "video not found or not finished yet"}, status_code=404)
    meta = json.loads((d / "seo.json").read_text(encoding="utf-8"))
    from upload import sanitize_metadata
    title, description, tags = sanitize_metadata(meta["title"], meta.get("description", ""), meta.get("tags", []))
    s = _s()
    cid = channels.resolve("meditation")
    return JSONResponse({
        "slug": slug, "title": title, "description": description, "tags": ", ".join(tags),
        "video_path": str(d / "video.mp4"), "folder": str(d),
        "size_gb": round((d / "video.mp4").stat().st_size / 1e9, 2),
        "thumbnail_url": f"/output_meditation/{d.name}/thumbnail.jpg" if (d / "thumbnail.jpg").exists() else None,
        "category": "Music" if str(s.category_id) == "10" else s.category_id,
        "channel": channels.channel_title("meditation"), "channel_id": cid,
        "upload_url": (f"https://studio.youtube.com/channel/{cid}/videos/upload?d=ud" if cid
                       else "https://www.youtube.com/upload"),
        "uploaded": (d / "uploaded.txt").exists(),
    })


@router.post("/api/meditation/{slug}/open-folder")
async def meditation_open_folder(slug: str) -> JSONResponse:
    """Open the video's folder in the file manager on this PC (the dashboard runs locally)."""
    d = _safe_dir(slug)
    if d is None or not d.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        if sys.platform == "win32":
            os.startfile(str(d))                                   # noqa: S606 — local folder of our own output
        else:
            import subprocess
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(d)])
    except Exception as exc:
        return JSONResponse({"error": f"could not open the folder: {exc}", "folder": str(d)}, status_code=500)
    return JSONResponse({"ok": True, "folder": str(d)})


_YT_ID = __import__("re").compile(r"(?:youtu\.be/|v=|/shorts/|/video/|/videos/)([A-Za-z0-9_-]{11})|^([A-Za-z0-9_-]{11})$")


@router.post("/api/meditation/{slug}/mark-uploaded")
async def meditation_mark_uploaded(slug: str, request: Request) -> JSONResponse:
    """After a manual upload: record the YouTube link so the video counts as uploaded (never re-uploaded)."""
    d = _safe_dir(slug)
    if d is None or not (d / "video.mp4").exists():
        return JSONResponse({"error": "video not found"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    m = _YT_ID.search(str((body or {}).get("url", "")).strip())
    if not m:
        return JSONResponse({"error": "paste the YouTube link of the uploaded video (e.g. https://youtu.be/abc123XYZ_0)"},
                            status_code=400)
    vid = m.group(1) or m.group(2)
    (d / "uploaded.txt").write_text(vid, encoding="utf-8")
    (d / "last_upload_error.txt").unlink(missing_ok=True)
    held = d / "held_for_review.json"
    if held.exists():
        held.replace(d / "approved_for_review.json")
    try:
        import db as _db
        _db.set_video_state(slug, "uploaded", video_id=vid)
    except Exception:
        pass
    await _core._broadcast({"type": "log", "level": "INFO",
                            "text": f"[meditation] {slug} marked as uploaded manually → https://youtu.be/{vid}"})
    return JSONResponse({"ok": True, "video_id": vid})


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


_SCHED_STATE = _core.BASE / "data" / "meditation_scheduler_state.json"


def _schedule_cfg() -> dict:
    from meditation import schedule as med_schedule
    raw = (read_json(_core.BASE / "schedule.json", default={}) or {}).get("meditation") or {}
    try:
        return med_schedule.normalize(raw)
    except ValueError:
        return {"enabled": False, "upload": True, "slots": [], "rotation": []}


def _schedule_view() -> dict:
    from meditation import schedule as med_schedule
    cfg = _schedule_cfg()
    state = read_json(_SCHED_STATE, default={}) or {}
    return {**cfg, "next_runs": med_schedule.next_runs(cfg, datetime.now()),
            "history": list(reversed(state.get("history") or []))[:10],
            "day_names": med_schedule.DAY_NAMES, "max_slots": med_schedule.MAX_SLOTS,
            "catch_up_hours": med_schedule.CATCH_UP_HOURS}


@router.get("/api/meditation/schedule")
async def meditation_schedule_get() -> JSONResponse:
    return JSONResponse(_schedule_view())


@router.post("/api/meditation/schedule")
async def meditation_schedule(request: Request) -> JSONResponse:
    """Save the daily schedule: {"enabled", "upload", "slots": [{"time", "days", "minutes", "theme",
    "custom_theme"}], "rotation": [...]} (an old {"enabled", "time", "count", "minutes"} body still works)."""
    from meditation import schedule as med_schedule
    try:
        body = await request.json()
        cfg = med_schedule.normalize(body)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "send the schedule as JSON"}, status_code=400)
    for sl in cfg["slots"]:
        if sl["custom_theme"]:
            from meditation import custom
            try:
                custom.clean_brief({"text": sl["custom_theme"]})
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": f"{sl['time']}: {exc}"}, status_code=400)
    sf = _core.BASE / "schedule.json"
    allcfg = read_json(sf, default={}) or {}
    was_on = bool(((allcfg.get("meditation") or {}).get("enabled")))
    allcfg["meditation"] = cfg
    atomic_write_json(sf, allcfg)
    if cfg["enabled"] and not was_on:              # switching on never fires the slots already passed today
        state = read_json(_SCHED_STATE, default={}) or {}
        state["enabled_at"] = datetime.now().isoformat(timespec="seconds")
        state["fired"] = list(state.get("fired") or []) + [k for k, _ in med_schedule.due(cfg, state, datetime.now())]
        atomic_write_json(_SCHED_STATE, state)
    return JSONResponse({"ok": True, "schedule": _schedule_view()})


async def _scheduled_run(key: str, slot: dict, theme: str | None, upload: bool) -> None:
    brief = {"text": slot["custom_theme"]} if slot.get("custom_theme") else None
    try:
        await _run_task(1, slot.get("minutes"), theme, not upload, brief)
    finally:
        cur = read_json(_s().out_root / "_current_run.json", default={}) or {}
        state = read_json(_SCHED_STATE, default={}) or {}
        for h in reversed(state.get("history") or []):
            if h.get("slot") == key:
                h["outcome"] = cur.get("state") or "finished"
                h["video"] = cur.get("slug")
                break
        atomic_write_json(_SCHED_STATE, state)


async def _meditation_scheduler_loop() -> None:
    """Every 30 s: start the next due slot (several a day, chosen weekdays, own length and theme).
    A slot waits while another video is being made, for up to CATCH_UP_HOURS, then is skipped."""
    import runcontrol
    from meditation import schedule as med_schedule
    while True:
        try:
            await asyncio.sleep(30)
            cfg = _schedule_cfg()
            if not cfg.get("enabled"):
                continue
            now = datetime.now()
            state = read_json(_SCHED_STATE, default={}) or {}
            if state.get("last_fired_date") and not state.get("fired"):     # state from the old one-a-day loop
                state["fired"] = [k for k, _ in med_schedule.due(cfg, {}, now)
                                  if k.startswith(state["last_fired_date"])]
            for key in med_schedule.expired(cfg, state, now):
                state = med_schedule.record(state, key, "skipped", "the app was busy or closed during its window")
                _core.logger.warning(f"Meditation schedule: the {key} run was skipped (app busy or closed)")
            atomic_write_json(_SCHED_STATE, state)
            todo = med_schedule.due(cfg, state, now)
            if not todo or _proc["running"] or runcontrol.lock_holder(runcontrol.MEDITATION_LOCK_FILE):
                continue
            key, slot = todo[0]
            theme, state = med_schedule.pick_theme(slot, cfg, state)
            state = med_schedule.record(state, key, "started",
                                        f"{slot.get('minutes') or 'default'} min, theme {theme or 'auto'}")
            atomic_write_json(_SCHED_STATE, state)
            _core.logger.info(f"Meditation schedule: starting the {key} run (theme {theme or 'auto'})")
            _proc["running"] = True
            asyncio.create_task(_scheduled_run(key, slot, theme, cfg.get("upload", True)))
        except asyncio.CancelledError:
            break
        except Exception as exc:
            _core.logger.debug(f"Meditation scheduler error: {exc}")
