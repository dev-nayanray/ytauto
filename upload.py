"""
Authenticates with YouTube via OAuth desktop flow and uploads videos.

First run: the browser opens for the Google OAuth consent screen.
Subsequent runs: token.json is refreshed silently.

Upload behaviour:
  • Privacy defaults to "public" so videos get impressions immediately.
    Override with YOUTUBE_PRIVACY=private in .env to schedule manually.
  • The upload uses the resumable protocol (safe for large files / slow links).
  • Skips upload if output_dir/uploaded.txt already exists (idempotent).

NOTE: If you add new scopes to SCOPES, delete token.json and re-run OAuth so the
token is re-issued with the updated scope set.

About end screens, cards, and pinned comments
----------------------------------------------
These are NOT implemented here, and can't be: the YouTube Data API v3 has no
`endScreens` or `cards` resource at all (confirmed by enumerating every
resource the client exposes — the closest thing, `playlistImages`, is
unrelated), and comment pinning is likewise a YouTube Studio-UI-only action
with no API equivalent (`comments().setModerationStatus()` only supports
held/published/rejected). This is the same category of limitation as
impressions/CTR in youtube_analytics.py — not a missing feature here, a gap
in the public API itself. Playlists and posting (non-pinned) comments ARE
real API resources and are implemented below.
"""
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from config import (
    BASE_DIR,
    YOUTUBE_CATEGORY_ID,
    YOUTUBE_CLIENT_SECRETS,
    YOUTUBE_TOKEN_FILE,
    YOUTUBE_PRIVACY,
)

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/spreadsheets",
]


# ── Auth ───────────────────────────────────────────────────────────────────────

def _check_secrets_type() -> None:
    """Raise a clear error if client_secrets.json is 'web' type instead of 'installed'."""
    import json as _json
    raw = _json.loads(YOUTUBE_CLIENT_SECRETS.read_text(encoding="utf-8"))
    if "web" in raw and "installed" not in raw:
        raise ValueError(
            "client_secrets.json is a 'Web Application' credential.\n"
            "YouTube OAuth from a desktop app requires an 'Desktop App' credential.\n\n"
            "Fix:\n"
            "  1. Go to https://console.cloud.google.com/apis/credentials\n"
            "  2. Click '+ CREATE CREDENTIALS' → 'OAuth client ID'\n"
            "  3. Application type: 'Desktop app'\n"
            "  4. Download the JSON and save it as client_secrets.json\n"
            "     (replacing the current Web Application file)"
        )


def get_youtube_service():
    """Return an authenticated YouTube API service object."""
    creds: Credentials | None = None

    if YOUTUBE_TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(YOUTUBE_TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            logger.info("Refreshing YouTube OAuth token…")
            creds.refresh(Request())
        else:
            if not YOUTUBE_CLIENT_SECRETS.exists():
                raise FileNotFoundError(
                    f"client_secrets.json not found at {YOUTUBE_CLIENT_SECRETS}. "
                    "Download it from Google Cloud Console → APIs & Services → Credentials."
                )
            _check_secrets_type()
            logger.info("Opening browser for YouTube OAuth consent…")
            flow = InstalledAppFlow.from_client_secrets_file(
                str(YOUTUBE_CLIENT_SECRETS), SCOPES
            )
            creds = flow.run_local_server(port=0)

        YOUTUBE_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        logger.info(f"Credentials saved → {YOUTUBE_TOKEN_FILE}")

    return build("youtube", "v3", credentials=creds)


# ── Description placeholder resolution ──────────────────────────────────────────

_channel_url_cache: str | None = None


def _get_channel_url(youtube) -> str:
    """Real channel URL (custom handle if set, else /channel/ID) — cached for the process lifetime."""
    global _channel_url_cache
    if _channel_url_cache:
        return _channel_url_cache
    try:
        resp = youtube.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items", [])
        if items:
            ch_id = items[0]["id"]
            handle = items[0]["snippet"].get("customUrl")
            _channel_url_cache = f"https://youtube.com/{handle}" if handle else f"https://youtube.com/channel/{ch_id}"
            return _channel_url_cache
    except Exception as exc:
        logger.debug(f"Could not resolve channel URL: {exc}")
    return ""


def _recent_video_links(output_dir: Path, limit: int = 3) -> str:
    """Real links to the channel's own recently uploaded videos — genuine 'watch next' value, not a placeholder."""
    from config import OUTPUT_DIR
    import json as _json
    links: list[str] = []
    try:
        dirs = sorted(
            (d for d in OUTPUT_DIR.iterdir() if d.is_dir()),
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
    except Exception:
        return ""
    for d in dirs:
        if d.resolve() == output_dir.resolve():
            continue
        uploaded = d / "uploaded.txt"
        seo_path = d / "seo.json"
        if not (uploaded.exists() and seo_path.exists()):
            continue
        try:
            vid_id = uploaded.read_text(encoding="utf-8").strip()
            title = _json.loads(seo_path.read_text(encoding="utf-8")).get("title", d.name)
            links.append(f"• {title}: https://youtu.be/{vid_id}")
        except Exception:
            continue
        if len(links) >= limit:
            break
    return "\n".join(links)


def _resolve_description_placeholders(desc: str, youtube, output_dir: Path) -> str:
    """Fill in [CHANNEL_LINK] / [RELATED_LINKS] with real URLs before upload."""
    if "[CHANNEL_LINK]" in desc:
        channel_url = _get_channel_url(youtube)
        desc = desc.replace(
            "[CHANNEL_LINK]",
            f"👉 Subscribe: {channel_url}" if channel_url else "",
        )
    if "[RELATED_LINKS]" in desc:
        links = _recent_video_links(output_dir)
        desc = desc.replace(
            "[RELATED_LINKS]",
            links if links else "(more videos coming soon — subscribe to catch them)",
        )
    return desc


# ── Playlist auto-assignment ─────────────────────────────────────────────────────
# Content pillars from .claude/CHANNEL-IDENTITY.md — kept in sync manually
# since that file is the documented single source of truth for niche logic.
_PLAYLIST_PILLARS: dict[str, tuple[str, ...]] = {
    "AI Tools & Reviews": ("ai tool", "ai tools", "chatgpt alternative", "claude ai",
                            "gemini", "perplexity", "best ai", "free ai"),
    "Make Money with AI": ("make money", "side hustle", "passive income", "earn online",
                            "freelance", "ai income"),
    "Python & Coding Automation": ("python", "automation", "no-code", "n8n", "zapier",
                                    "coding", "build with ai", "automate"),
    "ChatGPT Tips & Prompts": ("chatgpt", "prompt engineering", "prompt", "gpt"),
    "AI Productivity": ("productivity", "save time", "workflow", "daily tasks", "work smarter"),
    "Tech Explained": ("tech explained", "ai explained", "how does ai", "beginner",
                        "machine learning", "explained"),
}

_PLAYLIST_CACHE_FILE = BASE_DIR / "playlist_cache.json"


def _classify_pillar(keyword: str) -> str:
    kw = keyword.lower()
    for pillar, markers in _PLAYLIST_PILLARS.items():
        if any(m in kw for m in markers):
            return pillar
    return "AI Tools & Reviews"   # sensible default — the broadest pillar


def _load_playlist_cache() -> dict:
    if _PLAYLIST_CACHE_FILE.exists():
        try:
            return json.loads(_PLAYLIST_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_playlist_cache(cache: dict) -> None:
    _PLAYLIST_CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")


def _get_or_create_playlist(youtube, title: str) -> Optional[str]:
    """Returns the playlist ID for *title*, creating it on the channel if it doesn't exist yet."""
    cache = _load_playlist_cache()
    if title in cache:
        return cache[title]
    try:
        resp = youtube.playlists().insert(
            part="snippet,status",
            body={
                "snippet": {"title": title, "description": f"{title} — auto-organized by ytauto"},
                "status": {"privacyStatus": "public"},
            },
        ).execute()
        playlist_id = resp["id"]
        cache[title] = playlist_id
        _save_playlist_cache(cache)
        logger.info(f"Created playlist '{title}' → {playlist_id}")
        return playlist_id
    except Exception as exc:
        logger.warning(f"Could not create/find playlist '{title}': {exc}")
        return None


def assign_to_playlist(youtube, video_id: str, keyword: str) -> Optional[str]:
    """Adds *video_id* to the playlist matching its content pillar. Returns the playlist title, or None."""
    pillar = _classify_pillar(keyword)
    playlist_id = _get_or_create_playlist(youtube, pillar)
    if not playlist_id:
        return None
    try:
        youtube.playlistItems().insert(
            part="snippet",
            body={"snippet": {"playlistId": playlist_id,
                               "resourceId": {"kind": "youtube#video", "videoId": video_id}}},
        ).execute()
        logger.info(f"Added video {video_id} to playlist '{pillar}'")
        return pillar
    except Exception as exc:
        logger.warning(f"Could not add video {video_id} to playlist '{pillar}': {exc}")
        return None


# ── Engagement comment (pinning is Studio-UI-only — see module docstring) ───────

def post_engagement_comment(youtube, video_id: str, seo: dict) -> bool:
    """
    Posts a real top-level comment designed to prompt replies (a specific
    question related to the video). NOT pinned — the API has no pin
    capability at all (see module docstring). The caller should still pin
    it manually in Studio for the visibility boost; this just saves typing
    the comment itself.
    """
    title = seo.get("title", "")
    question = (
        f"What's your experience with this? Drop a comment — I read and reply to every one 👇"
    )
    try:
        youtube.commentThreads().insert(
            part="snippet",
            body={"snippet": {"videoId": video_id,
                               "topLevelComment": {"snippet": {"textOriginal": question}}}},
        ).execute()
        logger.info(f"Posted engagement comment on {video_id}")
        return True
    except Exception as exc:
        logger.warning(f"Could not post engagement comment on {video_id}: {exc}")
        return False


# ── Upload ─────────────────────────────────────────────────────────────────────

def _build_status(publish_at: datetime) -> dict:
    """
    Build the upload's 'status' block.

    v3: YOUTUBE_PRIVACY == "scheduled" (the new default — see config.py)
    uploads as private and sets YouTube's own `publishAt` field so the
    platform itself flips the video public at *publish_at*. v1/v2 computed
    a publish_at schedule (get_publish_schedule() below) but never actually
    sent it to the API — every video published immediately-public regardless
    of the computed stagger, which was pure bookkeeping with no effect.

    Any explicit literal value ("public"/"private"/"unlisted", e.g. an
    existing install's .env override) is sent through unchanged with no
    publishAt — identical to v1/v2 behavior for anyone who already set this.
    """
    if YOUTUBE_PRIVACY == "scheduled":
        # YouTube requires privacyStatus="private" whenever publishAt is set,
        # and publishAt must be a future RFC3339 UTC timestamp.
        publish_at_utc = publish_at.astimezone(timezone.utc)
        return {
            "privacyStatus": "private",
            "publishAt": publish_at_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "selfDeclaredMadeForKids": False,
        }
    return {
        "privacyStatus": YOUTUBE_PRIVACY,
        "selfDeclaredMadeForKids": False,
    }


def upload_video(
    video_path: Path,
    thumbnail_path: Path,
    seo: dict,
    publish_at: datetime,
    output_dir: Path,
) -> str:
    """
    Upload *video_path* to YouTube.

    Returns the YouTube video ID.
    Skips and returns the stored ID if output_dir/uploaded.txt already exists.
    """
    sentinel = output_dir / "uploaded.txt"
    if sentinel.exists():
        video_id = sentinel.read_text(encoding="utf-8").strip()
        logger.info(f"Upload cache hit (video ID: {video_id})")
        return video_id

    youtube = get_youtube_service()

    title: str = seo.get("title", "Untitled Video")
    desc: str = seo.get("description", "")
    tags: list[str] = seo.get("tags", [])
    hashtags: list[str] = seo.get("hashtags", [])

    # Hashtags first (YouTube shows up to 3 above the title when they're
    # near the top of the description — and it puts them right next to the
    # hook, which is what actually gets read before "Show more"), then the
    # generated description with its [CHANNEL_LINK]/[RELATED_LINKS]
    # placeholders resolved to real URLs. Those placeholders were being
    # requested in seo.py's prompt but nothing ever filled them in — every
    # real published video's description previously ended with the literal,
    # broken-looking text "[CHANNEL_LINK]" and "[RELATED_LINKS]".
    desc = _resolve_description_placeholders(desc, youtube, output_dir)
    full_description = " ".join(hashtags) + "\n\n" + desc

    body = {
        "snippet": {
            "title": title,
            "description": full_description,
            "tags": tags,
            "categoryId": YOUTUBE_CATEGORY_ID,
            "defaultLanguage": "en",
        },
        "status": _build_status(publish_at),
    }

    if YOUTUBE_PRIVACY == "scheduled":
        mode_desc = f"scheduled for {publish_at.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    else:
        mode_desc = f"{YOUTUBE_PRIVACY}, immediate"
    logger.info(f"Uploading '{title}'  ({mode_desc})…")
    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        resumable=True,
        chunksize=256 * 1_024,
    )
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    video_id = _execute_resumable(request)
    logger.info(f"Upload complete — video ID: {video_id}")

    # Set custom thumbnail (requires channel to be verified on YouTube)
    try:
        _set_thumbnail(youtube, video_id, thumbnail_path)
    except Exception as exc:
        logger.warning(f"Thumbnail upload failed (non-fatal): {exc}")

    # Playlist auto-assignment + an engagement-prompting comment. Both are
    # non-fatal — a failure here must never undo an otherwise-successful
    # upload.
    try:
        assign_to_playlist(youtube, video_id, title)
    except Exception as exc:
        logger.warning(f"Playlist assignment failed (non-fatal): {exc}")
    try:
        post_engagement_comment(youtube, video_id, seo)
    except Exception as exc:
        logger.warning(f"Engagement comment failed (non-fatal): {exc}")

    sentinel.write_text(video_id, encoding="utf-8")
    (output_dir / "publish_at.txt").write_text(publish_at.isoformat(), encoding="utf-8")
    return video_id


def _execute_resumable(request) -> str:
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            pct = int(status.progress() * 100)
            logger.info(f"  Progress: {pct}%")
    return response["id"]


def _set_thumbnail(youtube, video_id: str, thumbnail_path: Path) -> None:
    logger.info("Setting thumbnail…")
    youtube.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg"),
    ).execute()
    logger.info("Thumbnail set.")


# ── Schedule helpers ───────────────────────────────────────────────────────────

def get_publish_schedule(count: int, start_hours_ahead: int = 2) -> list[datetime]:
    """
    Return *count* UTC datetimes, staggered 2 hours apart, starting
    *start_hours_ahead* hours from now.
    """
    base = datetime.now(timezone.utc) + timedelta(hours=start_hours_ahead)
    return [base + timedelta(hours=i * 2) for i in range(count)]
