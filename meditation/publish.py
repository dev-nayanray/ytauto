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


def ensure_playlist_and_add(yt, video_id: str, playlist_title: str) -> str | None:
    """Find or create *playlist_title* on the connected channel and insert *video_id* into it."""
    if not playlist_title or not video_id:
        return None
    try:
        resp = yt.playlists().list(part="snippet", mine=True, maxResults=50).execute()
        pl_id = None
        for item in resp.get("items") or []:
            if (item.get("snippet") or {}).get("title", "").strip().lower() == playlist_title.strip().lower():
                pl_id = item.get("id")
                break
        if not pl_id:
            created = yt.playlists().insert(
                part="snippet,status",
                body={
                    "snippet": {"title": playlist_title.strip(), "description": f"{playlist_title.strip()} playlist."},
                    "status": {"privacyStatus": "public"},
                },
            ).execute()
            pl_id = created.get("id")
        if pl_id:
            yt.playlistItems().insert(
                part="snippet",
                body={"snippet": {"playlistId": pl_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}},
            ).execute()
            logger.info(f"Added video {video_id} to playlist '{playlist_title}' ({pl_id})")
        return pl_id
    except Exception as exc:
        logger.warning(f"Playlist assignment '{playlist_title}' skipped (non-fatal): {exc}")
        return None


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

    # Guard against accidentally publishing Quran Recitation onto a non-Islamic meditation channel.
    if (meta.get("format_style") == "quran_recitation" or meta.get("theme") == "Quran Recitation") and getattr(s, "quran_channel_guard", True):
        try:
            import channels
            from meditation.quran import check_quran_channel_safety
            ch_title = channels.channel_title("meditation") or getattr(s, "channel_name", "")
            ch_prof = channels.load_profile("meditation") or {}
            safe, msg = check_quran_channel_safety(ch_title, str(ch_prof.get("niche") or ""))
            if not safe:
                raise up.PublishBlocked(msg)
        except up.PublishBlocked:
            raise
        except Exception:
            pass

    preferred = preferred or (datetime.now(timezone.utc) + timedelta(hours=2))
    pa_file = out_dir / "publish_at.txt"
    with up._slot_lock:
        slot = up.next_publish_slot(preferred, root=s.out_root, cap=s.uploads_per_day, privacy=s.privacy)
        if slot is None:
            raise up.PublishBlocked(f"meditation daily cap reached ({s.uploads_per_day}/day)")
        pa_file.write_text(slot.isoformat(), encoding="utf-8")

    def upload(body: dict) -> str:
        from googleapiclient.http import MediaFileUpload
        media = MediaFileUpload(str(video), mimetype="video/mp4", resumable=True, chunksize=16 * 1024 * 1024)
        return up._execute_resumable(yt.videos().insert(part="snippet,status", body=body, media_body=media))

    try:
        yt = up.get_youtube_service(token_file=s.token_path, scopes=up.MEDITATION_SCOPES)
        import channels
        same, why = channels.verify_login("meditation", yt)
        if not same:                                   # never upload to the wrong channel
            raise up.PublishBlocked(why)
        title, description, tags = up.sanitize_metadata(
            meta["title"], meta["description"], meta.get("tags", []))
        is_quran = meta.get("format_style") == "quran_recitation"
        snippet = {"title": title, "description": description, "tags": tags,
                   "categoryId": "22" if is_quran else s.category_id,
                   "defaultLanguage": "ar" if is_quran else "en"}
        if is_quran:
            snippet["defaultAudioLanguage"] = "ar"
        # An instrumental track sends no audio language on purpose. YouTube answers "zxx" (no
        # linguistic content) when you read a video, but rejects it as input — sending it made
        # every meditation upload fail with INVALID_REQUEST_METADATA.
        body = {"snippet": snippet, "status": up._build_status(slot, privacy=s.privacy)}
        logger.info(f"Meditation upload: '{title}' ({video.stat().st_size / 1e9:.2f} GB)…")
        try:
            video_id = upload(body)
        except Exception as exc:          # the client library's own error type is not needed here
            if "INVALID_REQUEST_METADATA" not in str(exc):
                raise
            logger.warning("YouTube rejected some of the video's metadata — retrying with title, "
                           "description and tags only")
            video_id = upload({"snippet": {"title": title, "description": description, "tags": tags,
                                           "categoryId": snippet["categoryId"]},
                               "status": body["status"]})
    except BaseException:
        pa_file.unlink(missing_ok=True)
        raise

    sentinel.write_text(video_id, encoding="utf-8")
    try:
        up._set_thumbnail(yt, video_id, thumbnail)
    except Exception as exc:
        logger.warning(f"Meditation thumbnail upload failed (non-fatal): {exc}")
    if getattr(s, "auto_playlist", True) and meta.get("playlist"):
        ensure_playlist_and_add(yt, video_id, meta["playlist"])
    logger.info(f"Meditation video uploaded: https://youtu.be/{video_id} (publishes {slot.isoformat()})")
    return video_id
