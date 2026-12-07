"""
Authenticates with YouTube via OAuth desktop flow and uploads videos.

First run: the browser opens for the Google OAuth consent screen.
Subsequent runs: token.json is refreshed silently.

Upload behaviour:
  • Privacy defaults to "scheduled": uploaded private, YouTube flips it public
    at publish_at. "public" / "private" / "unlisted" are sent literally.
  • Every upload path (master.py, dashboard manual/approve/bulk, Telegram)
    goes through upload_video(), which enforces the publish guard:
      - rejected videos never upload;
      - videos held by the Quality Gate upload only with approved=True;
      - MAX_UPLOADS_PER_DAY is applied to *publish days*: in "scheduled"
        mode the video is pushed to the next free day instead of refused;
        in immediate modes the upload is refused once today's cap is used.
  • The upload uses the resumable protocol with retry/backoff on transient
    errors; uploaded.txt is written immediately after videos.insert succeeds
    so a crash in a later step can never cause a duplicate upload.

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
import os
import logging

from jsonio import atomic_write_text as _atomic_write_text
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

# Google client libraries are imported inside the functions that need them,
# so the publish guard / metadata helpers can be imported (and unit-tested)
# without the Google stack installed.

from config import (
    BASE_DIR,
    MAX_UPLOADS_PER_DAY,
    OUTPUT_DIR,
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

# Google rejects some clients' logins that mix YouTube scopes with Drive/Sheets scopes
# ("This request contains scopes that cannot be requested together"). So channel logins
# ask only for YouTube permissions, and Drive backups + Sheets sync use their own login.
YOUTUBE_FULL_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
WORKSPACE_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/spreadsheets",
]
WORKSPACE_TOKEN_FILE = Path(__file__).resolve().parent / "token_google.json"


def load_credentials(token_file: Path):
    """
    Load a saved login WITH THE SCOPES IT WAS GRANTED (read from the file).

    Passing a bigger scope list than the login has (e.g. the full SCOPES for a
    YouTube-only login) makes Google reject the hourly token refresh — every
    call then fails once the first access token expires. A refreshed token is
    saved back so other processes don't refresh again.
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    creds = Credentials.from_authorized_user_file(str(token_file))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        try:
            Path(token_file).write_text(creds.to_json(), encoding="utf-8")
        except OSError:
            pass
    return creds


def workspace_token_file() -> Path | None:
    """Login used for Google Drive backups and Sheets sync (separate from channel logins)."""
    import json as _json
    for f in (WORKSPACE_TOKEN_FILE, YOUTUBE_TOKEN_FILE):            # legacy: an old 5-scope token.json
        try:
            granted = set(_json.loads(Path(f).read_text(encoding="utf-8")).get("scopes") or [])
        except (OSError, ValueError):
            continue
        if set(WORKSPACE_SCOPES) <= granted:
            return Path(f)
    return None


# ── Auth ───────────────────────────────────────────────────────────────────────

WEB_CLIENT_REDIRECT = "http://localhost:8090/"


def _loopback_redirects(uris) -> list[tuple[str, int, bool]]:
    """(host, port, trailing_slash) of every http://localhost|127.0.0.1:<port> redirect URI, in order."""
    from urllib.parse import urlparse
    found = []
    for uri in uris or []:
        try:
            u = urlparse(str(uri))
            port = u.port
        except Exception:
            continue
        if u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1") and port and u.path in ("", "/"):
            found.append((u.hostname, port, str(uri).endswith("/")))
    return found


def _loopback_redirect(uris) -> tuple[str, int, bool] | None:
    found = _loopback_redirects(uris)
    return found[0] if found else None


def _login_port_free(port: int) -> bool:
    """Can the login listener take *port*? False while ytauto's own dashboard or another program holds it."""
    import socket
    for host in ("127.0.0.1", "localhost"):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
            s.bind((host, port))
        except OSError:
            return False
        finally:
            s.close()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex(("127.0.0.1", port)) != 0    # something answering there = taken
    except OSError:
        return True
    finally:
        s.close()


class LoginPortBusy(OSError):
    """The Google login listener could not take its port."""


def oauth_client_info(data: dict | None = None) -> dict:
    """
    Check a Google OAuth client JSON (the parsed file, or client_secrets.json).

    'Desktop app' clients ("installed") always work. 'Web application'
    clients work too when one of their Authorized redirect URIs is a
    localhost URL with a port — the login then listens on that port.
    Returns {"ok", "kind", "message", "redirect": (host, port, slash) | None}.
    """
    import json as _json
    if data is None:
        if not YOUTUBE_CLIENT_SECRETS.exists():
            return {"ok": False, "kind": None, "redirect": None,
                    "message": f"{YOUTUBE_CLIENT_SECRETS.name} is missing"}
        try:
            data = _json.loads(YOUTUBE_CLIENT_SECRETS.read_text(encoding="utf-8"))
        except Exception:
            return {"ok": False, "kind": None, "redirect": None, "message": "the file is not valid JSON"}
    if not isinstance(data, dict):
        return {"ok": False, "kind": None, "redirect": None, "message": "the file is not a Google OAuth client JSON"}
    kind = "installed" if "installed" in data else ("web" if "web" in data else None)
    if kind is None:
        return {"ok": False, "kind": None, "redirect": None,
                "message": "not a Google OAuth client file — download it from Google Cloud Console → "
                           "APIs & Services → Credentials (OAuth 2.0 Client IDs → ⬇ Download JSON)"}
    inner = data[kind] if isinstance(data[kind], dict) else {}
    if not inner.get("client_id") or not inner.get("client_secret"):
        return {"ok": False, "kind": kind, "redirect": None, "message": "the file has no client_id / client_secret"}
    if kind == "installed":
        return {"ok": True, "kind": kind, "redirect": None, "needs_redirect_setup": False,
                "console_url": None, "message": "ready (Desktop app client)"}
    console_url = ("https://console.cloud.google.com/apis/credentials/oauthclient/"
                   f"{inner['client_id']}" + (f"?project={inner['project_id']}" if inner.get("project_id") else ""))
    candidates = _loopback_redirects(inner.get("redirect_uris"))
    free = [r for r in candidates if _login_port_free(r[1])]
    redirect = free[0] if free else None
    if redirect is None and candidates:
        listed_8090 = [r for r in candidates if r[1] == 8090]
        if listed_8090:                         # registered, just busy right now (a login still open)
            redirect = listed_8090[0]
        else:
            busy = ", ".join(f"http://{h}:{p}/" for h, p, _ in candidates)
            return {"ok": True, "kind": kind, "redirect": ("localhost", 8090, True),
                    "needs_redirect_setup": True, "console_url": console_url,
                    "message": (f"Web client saved, but its login address ({busy}) is a port ytauto Studio or another "
                                f"program already uses. One step left in Google Cloud: add {WEB_CLIENT_REDIRECT} "
                                "under 'Authorized redirect URIs' of this client and press Save.")}
    if redirect is None:
        # The JSON lists no localhost redirect. Google only checks its own copy of the
        # client, so adding WEB_CLIENT_REDIRECT there is enough — no re-download needed.
        return {"ok": True, "kind": kind, "redirect": ("localhost", 8090, True),
                "needs_redirect_setup": True, "console_url": console_url,
                "message": (f"Web client saved. One step left in Google Cloud: add {WEB_CLIENT_REDIRECT} "
                            "under 'Authorized redirect URIs' of this client and press Save.")}
    return {"ok": True, "kind": kind, "redirect": redirect, "needs_redirect_setup": False,
            "console_url": console_url,
            "message": f"ready (Web client, login via http://{redirect[0]}:{redirect[1]}/)"}


def _check_secrets_type() -> dict:
    """Raise a clear error if client_secrets.json can't be used for a local login."""
    info = oauth_client_info()
    if not info["ok"]:
        raise ValueError(f"client_secrets.json: {info['message']}")
    return info


# The meditation channel only uploads videos/thumbnails and reads its own channel:
# one YouTube scope covers that. Asking for fewer scopes also avoids Google's
# "scopes that cannot be requested together" error on restricted OAuth clients.
MEDITATION_SCOPES = ["https://www.googleapis.com/auth/youtube"]


def secrets_ready() -> bool:
    """client_secrets.json exists and can be used for a local login (Desktop or Web client)."""
    try:
        return oauth_client_info()["ok"]
    except Exception:
        return False


def run_login(scopes: list):
    """Open the Google consent page in the browser and return the new credentials."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not YOUTUBE_CLIENT_SECRETS.exists():
        raise FileNotFoundError(
            f"client_secrets.json not found at {YOUTUBE_CLIENT_SECRETS}. "
            "Download it from Google Cloud Console → APIs & Services → Credentials."
        )
    info = _check_secrets_type()
    logger.info("Opening browser for YouTube OAuth consent…")
    flow = InstalledAppFlow.from_client_secrets_file(str(YOUTUBE_CLIENT_SECRETS), scopes)
    # Always show Google's account / brand-channel picker. Without it Google silently reuses the
    # account that is already signed in, so "connect another channel" connected the same one again.
    extra = {"prompt": "select_account consent", "access_type": "offline"}
    if info["redirect"]:      # Web client: must use its registered redirect URI exactly
        host, port, slash = info["redirect"]
        try:
            return flow.run_local_server(host=host, port=port, redirect_uri_trailing_slash=slash,
                                         open_browser=True, timeout_seconds=180, **extra)
        except OSError as exc:
            if isinstance(exc, LoginPortBusy) or exc.errno not in (48, 98, 10048)                     and "in use" not in str(exc).lower():
                raise
            raise LoginPortBusy(
                f"Port {port} is busy, so the Google login (http://{host}:{port}/) cannot start. "
                + ("Another Google login is probably still open: close that browser tab, wait a minute and try again."
                   if port == 8090 else
                   f"Add {WEB_CLIENT_REDIRECT} under 'Authorized redirect URIs' of your OAuth client in Google Cloud "
                   "Console, press Save, wait 5 minutes, then try again.")) from exc
    return flow.run_local_server(port=0, timeout_seconds=180, **extra)


def get_youtube_service(token_file: Optional[Path] = None, scopes: Optional[list] = None):
    """Return an authenticated YouTube API service object.

    *token_file* selects the channel: the default is the main channel's
    token.json; the meditation channel passes its own token file (the
    browser consent screen lets you pick that channel / brand account).
    """
    token_path = Path(token_file) if token_file else YOUTUBE_TOKEN_FILE
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None

    if token_path.exists():
        # the login's own granted scopes — never request more on refresh
        creds = Credentials.from_authorized_user_file(str(token_path))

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
            creds = run_login(scopes or SCOPES)

        token_path.write_text(creds.to_json(), encoding="utf-8")
        logger.info(f"Credentials saved → {token_path}")

    return build("youtube", "v3", credentials=creds)


# ── Publish guard (single enforcement point for every upload path) ─────────────

class PublishBlocked(Exception):
    """Raised by upload_video() when a video must not be uploaded right now."""


_slot_lock = threading.Lock()


def publish_guard(output_dir: Path, approved: bool = False) -> tuple[bool, str]:
    """(allowed, reason) — the review/rejection part of the publish guard."""
    if (output_dir / "rejected.json").exists():
        return False, "video was rejected in the review queue"
    if (output_dir / "held_for_review.json").exists() and not approved:
        return False, "video is held for review by the Quality Gate — approve it first"
    return True, ""


def _publish_dates(root: Optional[Path] = None) -> dict:
    """UTC date -> number of videos already scheduled/published that day (per channel output root)."""
    root = Path(root) if root else OUTPUT_DIR
    counts: dict = {}
    if not root.exists():
        return counts
    for d in root.iterdir():
        pa = d / "publish_at.txt"
        if not (d.is_dir() and pa.exists()):
            continue
        try:
            day = datetime.fromisoformat(pa.read_text(encoding="utf-8").strip()).astimezone(timezone.utc).date()
        except Exception:
            continue
        counts[day] = counts.get(day, 0) + 1
    return counts


def uploads_today(root: Optional[Path] = None) -> int:
    """Videos actually uploaded today (UTC), by uploaded.txt mtime."""
    root = Path(root) if root else OUTPUT_DIR
    if not root.exists():
        return 0
    today = datetime.now(timezone.utc).date()
    n = 0
    for d in root.iterdir():
        s = d / "uploaded.txt"
        if d.is_dir() and s.exists():
            if datetime.fromtimestamp(s.stat().st_mtime, tz=timezone.utc).date() == today:
                n += 1
    return n


def next_publish_slot(preferred: datetime, max_days_ahead: int = 60, root: Optional[Path] = None,
                      cap: Optional[int] = None, privacy: Optional[str] = None) -> Optional[datetime]:
    """
    In "scheduled" mode: the first time >= *preferred* (same time of day,
    moved forward a day at a time) whose UTC day still has fewer than
    MAX_UPLOADS_PER_DAY videos. In immediate modes: *preferred* if today's
    upload cap isn't used yet, else None.
    """
    preferred = preferred.astimezone(timezone.utc)
    cap = cap if cap is not None else MAX_UPLOADS_PER_DAY
    privacy = privacy or YOUTUBE_PRIVACY
    if privacy != "scheduled":
        return preferred if uploads_today(root) < cap else None
    counts = _publish_dates(root)
    slot = preferred
    for _ in range(max_days_ahead):
        if counts.get(slot.date(), 0) < cap:
            return slot
        slot += timedelta(days=1)
    return None


# ── Metadata validation (YouTube rejects the whole upload otherwise) ───────────

MAX_TITLE_CHARS = 100
MAX_DESCRIPTION_BYTES = 5000
MAX_TAGS_TOTAL_CHARS = 500


def _strip_angle(text: str) -> str:
    return text.replace("<", "").replace(">", "")


def _tags_length(tags: list[str]) -> int:
    # YouTube counts quotes around tags containing spaces, plus commas.
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


def sanitize_metadata(title: str, description: str, tags: list[str]) -> tuple[str, str, list[str]]:
    title = re.sub(r"\s+", " ", _strip_angle(title)).strip() or "Untitled Video"
    if len(title) > MAX_TITLE_CHARS:
        title = title[: MAX_TITLE_CHARS - 1].rstrip() + "…"

    description = _strip_angle(description)
    raw = description.encode("utf-8")
    if len(raw) > MAX_DESCRIPTION_BYTES:
        description = raw[: MAX_DESCRIPTION_BYTES - 3].decode("utf-8", errors="ignore").rstrip() + "..."

    clean_tags: list[str] = []
    seen: set[str] = set()
    for t in tags or []:
        t = _strip_angle(str(t)).replace(",", " ").strip()
        t = re.sub(r"\s+", " ", t)[:100]
        if not t or t.lower() in seen:
            continue
        if _tags_length(clean_tags + [t]) > MAX_TAGS_TOTAL_CHARS:
            break
        clean_tags.append(t)
        seen.add(t.lower())
    return title, description, clean_tags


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
    import state_store
    return state_store.load("playlist_cache", {}, legacy=_PLAYLIST_CACHE_FILE)


def _save_playlist_cache(cache: dict) -> None:
    import state_store
    state_store.save("playlist_cache", cache)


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
    for attempt in range(2):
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
            # A playlist deleted in Studio leaves a stale cached ID: drop it
            # and create a fresh playlist once.
            if attempt == 0 and ("playlistNotFound" in str(exc) or "404" in str(exc)):
                cache = _load_playlist_cache()
                cache.pop(pillar, None)
                _save_playlist_cache(cache)
                logger.info(f"Cached playlist for '{pillar}' no longer exists — recreating")
                continue
            logger.warning(f"Could not add video {video_id} to playlist '{pillar}': {exc}")
            return None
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

def _build_status(publish_at: datetime, privacy: Optional[str] = None) -> dict:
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
    privacy = privacy or YOUTUBE_PRIVACY
    if privacy == "scheduled":
        # YouTube requires privacyStatus="private" whenever publishAt is set,
        # and publishAt must be a future RFC3339 UTC timestamp.
        publish_at_utc = publish_at.astimezone(timezone.utc)
        return {
            "privacyStatus": "private",
            "publishAt": publish_at_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "selfDeclaredMadeForKids": False,
        }
    return {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": False,
    }


def upload_video(
    video_path: Path,
    thumbnail_path: Path,
    seo: dict,
    publish_at: datetime,
    output_dir: Path,
    approved: bool = False,
) -> str:
    """
    Upload *video_path* to YouTube and return the video ID.

    Skips and returns the stored ID if output_dir/uploaded.txt already exists.
    Raises PublishBlocked when the publish guard refuses (rejected, held for
    review without approval, or daily cap used in an immediate mode). In
    "scheduled" mode *publish_at* may be moved to the next free day.
    """
    sentinel = output_dir / "uploaded.txt"
    if sentinel.exists():
        video_id = sentinel.read_text(encoding="utf-8").strip()
        logger.info(f"Upload cache hit (video ID: {video_id})")
        return video_id

    allowed, reason = publish_guard(output_dir, approved=approved)
    if not allowed:
        raise PublishBlocked(reason)

    publish_at_file = output_dir / "publish_at.txt"
    # Reserve a publish slot under a lock so concurrent uploads (bulk,
    # dashboard + pipeline) can't all claim the same day.
    with _slot_lock:
        slot = next_publish_slot(publish_at)
        if slot is None:
            raise PublishBlocked(
                f"daily upload cap reached ({MAX_UPLOADS_PER_DAY}/day) — try again tomorrow"
                if YOUTUBE_PRIVACY != "scheduled" else
                "no free publish day in the next 60 days"
            )
        if slot.date() != publish_at.astimezone(timezone.utc).date():
            logger.info(f"Daily cap: moving publish time to next free day {slot.isoformat()}")
        publish_at = slot
        publish_at_file.write_text(publish_at.isoformat(), encoding="utf-8")

    try:
        youtube = get_youtube_service()

        hashtags: list[str] = seo.get("hashtags", [])
        # Hashtags first (YouTube shows up to 3 above the title), then the
        # description with [CHANNEL_LINK]/[RELATED_LINKS] resolved.
        desc = _resolve_description_placeholders(seo.get("description", ""), youtube, output_dir)
        title, full_description, tags = sanitize_metadata(
            seo.get("title", "Untitled Video"),
            " ".join(hashtags) + "\n\n" + desc,
            seo.get("tags", []),
        )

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
        from googleapiclient.http import MediaFileUpload
        media = MediaFileUpload(
            str(video_path),
            mimetype="video/mp4",
            resumable=True,
            chunksize=8 * 1_024 * 1_024,
        )
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        video_id = _execute_resumable(request)
    except BaseException:
        # Upload never happened — release the reserved publish slot.
        publish_at_file.unlink(missing_ok=True)
        raise

    # Write the sentinel FIRST: everything below is optional, and a crash
    # there must never lead to the same video being uploaded twice.
    sentinel.write_text(video_id, encoding="utf-8")
    logger.info(f"Upload complete — video ID: {video_id}")

    try:
        _set_thumbnail(youtube, video_id, thumbnail_path)
    except Exception as exc:
        logger.warning(f"Thumbnail upload failed (non-fatal): {exc}")

    try:
        assign_to_playlist(youtube, video_id, seo.get("keyword") or title)
    except Exception as exc:
        logger.warning(f"Playlist assignment failed (non-fatal): {exc}")

    # Comments are rejected on private videos, and "scheduled" uploads stay
    # private until publish_at — so in that mode the engagement comment is
    # posted later by post_publish_tasks(), once the video is live.
    if YOUTUBE_PRIVACY == "public":
        try:
            if post_engagement_comment(youtube, video_id, seo):
                (output_dir / "engagement_comment.txt").write_text(video_id, encoding="utf-8")
        except Exception as exc:
            logger.warning(f"Engagement comment failed (non-fatal): {exc}")
    return video_id


def post_publish_tasks(max_videos: int = 10) -> int:
    """
    Post the engagement comment on videos that have gone public since upload.

    Scheduled uploads stay private until publish_at, and YouTube rejects
    comments on private videos — so the comment that upload_video() used to
    attempt immediately failed every time. This runs periodically (dashboard
    milestone loop, end of each master.py run) and posts it once the video
    is live. Each video gets at most 3 attempts. Returns comments posted.
    """
    if not OUTPUT_DIR.exists():
        return 0
    now = datetime.now(timezone.utc)
    due: list[Path] = []
    for d in OUTPUT_DIR.iterdir():
        if not d.is_dir() or not (d / "uploaded.txt").exists():
            continue
        try:
            publish_at = datetime.fromisoformat((d / "publish_at.txt").read_text(encoding="utf-8").strip())
        except Exception:
            continue
        if publish_at.astimezone(timezone.utc) > now:
            continue
        # Live now: advance the state machine (scheduled -> published).
        try:
            import db as _db
            if (_db.get_video(d.name) or {}).get("state") == "scheduled":
                _db.set_video_state(d.name, "published")
        except Exception:
            pass
        if (d / "engagement_comment.txt").exists():
            continue
        attempts_file = d / "engagement_comment_attempts.txt"
        attempts = int(attempts_file.read_text() or 0) if attempts_file.exists() else 0
        if attempts >= 3:
            continue
        due.append(d)
    if not due:
        return 0

    youtube = get_youtube_service()
    posted = 0
    for d in due[:max_videos]:
        video_id = (d / "uploaded.txt").read_text(encoding="utf-8").strip()
        try:
            seo = json.loads((d / "seo.json").read_text(encoding="utf-8"))
        except Exception:
            seo = {}
        if post_engagement_comment(youtube, video_id, seo):
            (d / "engagement_comment.txt").write_text(video_id, encoding="utf-8")
            posted += 1
        else:
            attempts_file = d / "engagement_comment_attempts.txt"
            n = int(attempts_file.read_text() or 0) + 1 if attempts_file.exists() else 1
            attempts_file.write_text(str(n), encoding="utf-8")
    return posted


_RETRIABLE_STATUS = {500, 502, 503, 504}
_MAX_RETRIES = 8


def _execute_resumable(request) -> str:
    """Drive a resumable upload, retrying transient failures with exponential backoff."""
    from googleapiclient.errors import HttpError
    import http.client
    import socket

    retriable_exc = (http.client.HTTPException, socket.error, ConnectionError, TimeoutError)
    response = None
    retry = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                logger.info(f"  Progress: {int(status.progress() * 100)}%")
            retry = 0
        except HttpError as exc:
            if getattr(exc, "resp", None) is None or exc.resp.status not in _RETRIABLE_STATUS:
                raise
            err = exc
        except retriable_exc as exc:
            err = exc
        else:
            continue
        retry += 1
        if retry > _MAX_RETRIES:
            raise RuntimeError(f"Upload failed after {_MAX_RETRIES} retries: {err}")
        sleep_s = min(64, 2 ** retry) + random.random()
        logger.warning(f"  Transient upload error ({err}); retry {retry}/{_MAX_RETRIES} in {sleep_s:.0f}s")
        time.sleep(sleep_s)
    if "id" not in response:
        raise RuntimeError(f"Upload returned no video id: {response}")
    return response["id"]


def _set_thumbnail(youtube, video_id: str, thumbnail_path: Path) -> None:
    from googleapiclient.http import MediaFileUpload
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
