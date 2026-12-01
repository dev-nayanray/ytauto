"""
Upload a finished meditation video to the MEDITATION channel.

Uses the shared upload machinery (publish guard, metadata limits, resumable
upload with retries, publish-slot scheduling) but with this channel's own
token file, output folder, daily cap, privacy mode and category.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


def connect_channel(s) -> str:
    """Interactive one-time login for the meditation channel. Returns the channel title."""
    from upload import get_youtube_service
    from upload import MEDITATION_SCOPES
    yt = get_youtube_service(token_file=s.token_path, scopes=MEDITATION_SCOPES)
    resp = yt.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items") or []
    return items[0]["snippet"]["title"] if items else "(no channel found on this account)"


def upload_meditation(video: Path, thumbnail: Path, meta: dict, out_dir: Path, s,
                      approved: bool = False, preferred: datetime | None = None) -> str:
    import upload as up

    sentinel = out_dir / "uploaded.txt"
    if sentinel.exists():
        return sentinel.read_text(encoding="utf-8").strip()
    allowed, reason = up.publish_guard(out_dir, approved=approved)
    if not allowed:
        raise up.PublishBlocked(reason)
    if not s.token_path.exists():
        # Never open a browser login from an unattended run.
        raise up.PublishBlocked("meditation channel is not connected — run: python -m meditation auth")

    preferred = preferred or (datetime.now(timezone.utc) + timedelta(hours=2))
    pa_file = out_dir / "publish_at.txt"
    with up._slot_lock:
        slot = up.next_publish_slot(preferred, root=s.out_root, cap=s.uploads_per_day, privacy=s.privacy)
        if slot is None:
            raise up.PublishBlocked(f"meditation daily cap reached ({s.uploads_per_day}/day)")
        pa_file.write_text(slot.isoformat(), encoding="utf-8")

    try:
        yt = up.get_youtube_service(token_file=s.token_path, scopes=up.MEDITATION_SCOPES)
        title, description, tags = up.sanitize_metadata(
            meta["title"], meta["description"], meta.get("tags", []))
        body = {
            "snippet": {"title": title, "description": description, "tags": tags,
                        "categoryId": s.category_id, "defaultLanguage": "en",
                        "defaultAudioLanguage": "zxx"},       # zxx = no spoken language
            "status": up._build_status(slot, privacy=s.privacy),
        }
        from googleapiclient.http import MediaFileUpload
        media = MediaFileUpload(str(video), mimetype="video/mp4", resumable=True, chunksize=16 * 1024 * 1024)
        logger.info(f"Meditation upload: '{title}' ({video.stat().st_size / 1e9:.2f} GB)…")
        video_id = up._execute_resumable(yt.videos().insert(part="snippet,status", body=body, media_body=media))
    except BaseException:
        pa_file.unlink(missing_ok=True)
        raise

    sentinel.write_text(video_id, encoding="utf-8")
    try:
        up._set_thumbnail(yt, video_id, thumbnail)
    except Exception as exc:
        logger.warning(f"Meditation thumbnail upload failed (non-fatal): {exc}")
    logger.info(f"Meditation video uploaded: https://youtu.be/{video_id} (publishes {slot.isoformat()})")
    return video_id
