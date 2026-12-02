"""Per-video actions: upload, shorts, Drive/Sheets, auto-reply, optimizer, settings.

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
from web.core import logger, BASE

router = APIRouter()


@router.post("/api/upload/{slug}")
async def manual_upload(slug: str, approved: bool = False) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug)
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
    if f"upload:{slug}" in _core._active_tasks:
        return JSONResponse({"error": "upload already in progress"}, status_code=409)
    from upload import publish_guard
    ok, reason = publish_guard(video_dir, approved=approved)
    if not ok:
        return JSONResponse({"error": reason}, status_code=409)
    asyncio.create_task(_manual_upload_task(slug, video_dir, approved=approved))
    return JSONResponse({"status": "upload_started", "slug": slug})


async def _manual_upload_task(slug: str, video_dir: Path, approved: bool = False) -> bool:
    """Upload one video. Returns True on success. Records failures for the review queue."""
    await _core._task_start(f"upload:{slug}", "upload", slug, f"Uploading: {slug.replace('_',' ')}")
    try:
        label = slug.replace("_", " ")
        await _core._broadcast({"type": "log", "level": "INFO",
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
        await _core._broadcast({
            "type":     "upload_complete",
            "slug":     slug,
            "video_id": video_id,
            "videos":   _core._scan_videos(),
        })
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Upload complete — video ID: {video_id}"})
        return True
    except Exception as exc:
        try:
            (video_dir / "last_upload_error.txt").write_text(str(exc), encoding="utf-8")
        except Exception:
            pass
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Manual upload failed for {slug}: {exc}"})
        return False
    finally:
        await _core._task_end(f"upload:{slug}")


def _blocking_upload(
    video_path: Path, thumb_path: Path,
    seo: dict, publish_at: Any, output_dir: Path, approved: bool = False,
) -> str:
    from upload import upload_video
    return upload_video(video_path, thumb_path, seo, publish_at, output_dir, approved=approved)


@router.get("/api/settings")
async def get_settings() -> JSONResponse:
    import channel_settings
    return JSONResponse(channel_settings.load())


@router.post("/api/settings")
async def save_settings_endpoint(request: Request) -> JSONResponse:
    import channel_settings
    data = await request.json()
    channel_settings.save(data)
    await _core._broadcast({"type": "settings_saved", "settings": channel_settings.load()})
    return JSONResponse({"status": "saved"})


@router.get("/api/settings/keys")
async def get_api_keys() -> JSONResponse:
    """Which API keys are set (masked — secrets never leave the server)."""
    import api_keys
    return JSONResponse(api_keys.status())


@router.post("/api/settings/keys")
async def save_api_keys(request: Request) -> JSONResponse:
    """Save keys to .env and apply them live. Body: {"values": {...}, "clear": [...]}."""
    import api_keys
    data = await request.json()
    if not isinstance(data, dict):
        return JSONResponse({"error": "expected a JSON object"}, status_code=400)
    values = data.get("values") if isinstance(data.get("values"), dict) else {}
    clear = data.get("clear") if isinstance(data.get("clear"), list) else []
    try:
        result = await asyncio.to_thread(api_keys.save, values, clear)
    except OSError as exc:
        return JSONResponse({"error": f"Could not write .env: {exc}"}, status_code=500)
    if result["errors"]:
        return JSONResponse({**result, **api_keys.status()}, status_code=400)
    await _core._broadcast({"type": "log", "level": "INFO",
                            "text": "API keys updated: " + ", ".join(result["saved"] + result["cleared"])})
    if any(n.startswith("TELEGRAM_") for n in result["saved"] + result["cleared"]) and _core._restart_telegram:
        await _core._restart_telegram()          # pick up the new bot token / chat id now
        await asyncio.sleep(1.5)                 # let it say hello to Telegram before we report status
    return JSONResponse({**result, **api_keys.status()})


@router.get("/api/settings/telegram")
async def telegram_status() -> JSONResponse:
    """Is the bot listening, and which chats messaged it without being TELEGRAM_CHAT_ID?"""
    import telegram_commands as tc
    from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
    chat = str(TELEGRAM_CHAT_ID).strip()
    chat_ok, chat_error = None, None
    if TELEGRAM_BOT_TOKEN and chat:
        def _check() -> tuple[bool, str | None]:
            import requests
            try:
                r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getChat",
                                 params={"chat_id": chat}, timeout=10).json()
            except Exception as exc:
                return False, f"could not reach Telegram ({type(exc).__name__})"
            if r.get("ok"):
                return True, None
            desc = r.get("description") or "unknown error"
            if "chat not found" in desc.lower():
                return False, "chat not found"
            return False, desc
        chat_ok, chat_error = await asyncio.to_thread(_check)
    bot = tc.listener_state.get("bot")
    return JSONResponse({**tc.listener_state, "chat_id_set": bool(chat), "chat_ok": chat_ok,
                         "chat_error": chat_error, "bot_link": f"https://t.me/{bot}" if bot else None,
                         "unknown_chats": [{"id": k, **v} for k, v in tc.recent_unknown_chats.items()]})


@router.post("/api/settings/keys/test")
async def test_api_key(request: Request) -> JSONResponse:
    """Check one key against its provider (the typed value, or the saved one)."""
    import api_keys
    data = await request.json()
    name = str((data or {}).get("name", ""))
    ok, message = await asyncio.to_thread(api_keys.test, name, str((data or {}).get("value") or ""))
    return JSONResponse({"name": name, "ok": ok, "message": message})


@router.get("/api/auto-reply/stats")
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


@router.post("/api/drive-backup/{slug}")
async def drive_backup_one(slug: str) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "Video not found"}, status_code=404)
    if not (video_dir / "video.mp4").exists():
        return JSONResponse({"error": "video.mp4 not assembled yet"}, status_code=400)
    if (video_dir / "drive_id.txt").exists():
        fid = (video_dir / "drive_id.txt").read_text(encoding="utf-8").strip()
        return JSONResponse({"status": "already_backed_up", "drive_id": fid})
    asyncio.create_task(_drive_backup_task(slug, video_dir))
    return JSONResponse({"status": "started"})


@router.post("/api/drive-backup-all")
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
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Drive backup starting: {title[:55]}"})
        from gdrive import upload_to_drive
        file_id = await asyncio.to_thread(upload_to_drive, video_dir / "video.mp4", title, video_dir)
        await _core._broadcast({"type": "drive_backup_complete", "slug": slug, "drive_id": file_id})
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Drive backup complete — ID: {file_id}"})
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Drive backup failed ({slug}): {exc}"})


async def _drive_backup_all_task(slugs: list[str]) -> None:
    for slug in slugs:
        await _drive_backup_task(slug, OUTPUT_DIR / slug)


@router.post("/api/auto-reply/{slug}")
async def auto_reply(slug: str) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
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
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Auto-reply: fetching comments for {slug}…"})
        count = await asyncio.to_thread(_blocking_auto_reply, video_id, video_dir)
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Auto-reply: posted {count} replies"})
        await _core._broadcast({"type": "auto_reply_done", "slug": slug, "count": count})
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Auto-reply failed ({slug}): {exc}"})


def _blocking_auto_reply(video_id: str, video_dir: Path) -> int:
    from auto_reply import reply_to_comments
    return reply_to_comments(video_id, video_dir)


@router.post("/api/upload-short/{slug}")
async def upload_short_endpoint(slug: str) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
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
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Uploading short for '{keyword[:50]}'…"})
        from shorts import upload_short
        video_id = await asyncio.to_thread(upload_short, short_path, keyword, video_dir)
        await _core._broadcast({"type": "short_done", "slug": slug, "video_id": video_id,
                          "url": f"https://youtube.com/shorts/{video_id}"})
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Short uploaded → https://youtube.com/shorts/{video_id}"})
        try:
            from telegram_bot import notify_short_complete
            await asyncio.to_thread(notify_short_complete, keyword, video_id)
        except Exception:
            pass
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Short upload failed ({slug}): {exc}"})


@router.post("/api/make-short/{slug}")
async def make_short(slug: str) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "Video not found"}, status_code=404)
    asyncio.create_task(_short_task(slug, video_dir))
    return JSONResponse({"status": "started"})


async def _short_task(slug: str, video_dir: Path) -> None:
    await _core._task_start(f"short:{slug}", "short", slug, f"Generating Short: {slug.replace('_',' ')}")
    try:
        keyword = slug.replace("_", " ")
        if (video_dir / "seo.json").exists():
            import json as _json
            keyword = _json.loads((video_dir / "seo.json").read_text("utf-8")).get("title", keyword)[:60]
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Shorts: generating for '{keyword[:50]}'…"})
        from shorts import generate_short, upload_short
        short_path = await asyncio.to_thread(generate_short, keyword, video_dir)
        video_id   = await asyncio.to_thread(upload_short, short_path, keyword, video_dir)
        await _core._broadcast({"type": "short_done", "slug": slug, "video_id": video_id,
                          "url": f"https://youtube.com/shorts/{video_id}"})
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Short uploaded → https://youtube.com/shorts/{video_id}"})
        # Telegram notification
        try:
            from telegram_bot import notify_short_complete
            await asyncio.to_thread(notify_short_complete, keyword, video_id)
        except Exception:
            pass
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Short failed ({slug}): {exc}"})
    finally:
        await _core._task_end(f"short:{slug}")


@router.get("/api/sheets/url")
async def sheets_url() -> JSONResponse:
    try:
        from sheets import get_sheet_url
        url = get_sheet_url()
        return JSONResponse({"url": url})
    except Exception as exc:
        return JSONResponse({"url": "", "error": str(exc)})


@router.post("/api/sheets/sync/{slug}")
async def sheets_sync(slug: str) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    asyncio.create_task(_sheets_sync_task(slug, video_dir))
    return JSONResponse({"status": "started"})


async def _sheets_sync_task(slug: str, video_dir: Path) -> None:
    try:
        keyword = slug.replace("_", " ")
        from sheets import sync_video
        url = await asyncio.to_thread(sync_video, keyword, video_dir)
        await _core._broadcast({"type": "sheets_sync_done", "slug": slug, "url": url})
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Sheets synced for {slug}: {url}"})
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Sheets sync failed ({slug}): {exc}"})


@router.post("/api/sheets/sync-all")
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
                _core.logger.warning(f"Sheets sync failed for {d.name}: {exc}")
    await _core._broadcast({"type": "log", "level": "INFO",
                      "text": f"Sheets: synced {count} videos"})


@router.post("/api/telegram/test")
async def telegram_test() -> JSONResponse:
    try:
        from telegram_bot import test_connection
        ok = await asyncio.to_thread(test_connection)
        return JSONResponse({"ok": ok})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)})


@router.get("/api/optimizer/ranks/all")
async def optimizer_ranks() -> JSONResponse:
    try:
        from channel_optimizer import get_all_ranks
        return JSONResponse(get_all_ranks())
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


@router.get("/api/optimizer/{slug}")
async def optimizer_audit(slug: str) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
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


@router.get("/api/videos/states")
async def video_states() -> JSONResponse:
    """Where every video is in the pipeline (db.VIDEO_STATES), newest first, with failure reasons."""
    import db as _db
    states = await asyncio.to_thread(_db.get_video_states)
    counts: dict[str, int] = {}
    for v in states:
        counts[v["state"]] = counts.get(v["state"], 0) + 1
    return JSONResponse({"videos": states, "counts": counts})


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
    for v in _core._scan_videos():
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


@router.post("/api/bulk/upload-all")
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


@router.post("/api/bulk/short-all")
async def bulk_short_all() -> JSONResponse:
    """Generate a Short for every video that doesn't have one yet."""
    pending = [v for v in _core._scan_videos()
               if v.get("stages", {}).get("assemble") and not v.get("has_short")]
    if not pending:
        return JSONResponse({"status": "nothing_to_do", "count": 0})
    for v in pending:
        asyncio.create_task(_short_task(v["slug"], OUTPUT_DIR / v["slug"]))
    return JSONResponse({"status": "started", "count": len(pending),
                         "slugs": [v["slug"] for v in pending]})


@router.post("/api/bulk/reply-all")
async def bulk_reply_all() -> JSONResponse:
    """Auto-reply to comments on every uploaded video."""
    uploaded = [v for v in _core._scan_videos() if v.get("video_id")]
    if not uploaded:
        return JSONResponse({"status": "nothing_to_do", "count": 0})
    for v in uploaded:
        asyncio.create_task(_auto_reply_task(v["slug"], v["video_id"], OUTPUT_DIR / v["slug"]))
    return JSONResponse({"status": "started", "count": len(uploaded)})


@router.get("/api/video/{slug}/detail")
async def video_detail(slug: str) -> JSONResponse:
    """Return full metadata for a single video: SEO, script preview, stats."""
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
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


@router.post("/api/regen/thumbnail/{slug}")
async def regen_thumbnail(slug: str) -> JSONResponse:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    if not (video_dir / "seo.json").exists():
        return JSONResponse({"error": "no seo.json — run pipeline first"}, status_code=400)
    asyncio.create_task(_regen_thumbnail_task(slug, video_dir))
    return JSONResponse({"status": "started"})


async def _regen_thumbnail_task(slug: str, video_dir: Path) -> None:
    await _core._task_start(f"thumb:{slug}", "thumbnail", slug, f"Regenerating thumbnail: {slug.replace('_', ' ')}")
    await _core._broadcast({"type": "log", "level": "INFO",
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

        await _core._broadcast({"type": "thumbnail_done", "slug": slug})
        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": f"Thumbnail regenerated for {slug}"})
    except Exception as exc:
        await _core._broadcast({"type": "log", "level": "ERROR",
                          "text": f"Thumbnail regen failed ({slug}): {exc}"})
    finally:
        await _core._task_end(f"thumb:{slug}")
