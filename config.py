"""
Global configuration — loads .env and exposes typed constants.
All modules import from here; never hardcode secrets elsewhere.
"""
import os
import logging
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


# ── FFmpeg resolver ────────────────────────────────────────────────────────────
def _find_exe(name: str) -> str:
    """
    Return the absolute path to ffmpeg or ffprobe.
    Checks PATH first, then the WinGet links directory that winget uses on
    Windows 11 when it installs Gyan.FFmpeg.
    """
    found = shutil.which(name)
    if found:
        return found
    if sys.platform == "win32":
        # winget installs shims here; not always on PATH in existing shells
        winget_links = (
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "Microsoft" / "WinGet" / "Links"
        )
        candidate = winget_links / f"{name}.exe"
        if candidate.exists():
            return str(candidate)
    return name  # last resort — let subprocess raise a clear error


FFMPEG_EXE:  str = _find_exe("ffmpeg")
FFPROBE_EXE: str = _find_exe("ffprobe")

# Add the resolved ffmpeg directory to the process PATH so that third-party
# libraries that call "ffmpeg" as a bare command (e.g. openai-whisper) also
# find it, even when the system PATH hasn't been refreshed in the shell.
_ffmpeg_dir = str(Path(FFMPEG_EXE).parent)
if _ffmpeg_dir not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")

# ── Directories ────────────────────────────────────────────────────────────────
BASE_DIR: Path = Path(__file__).parent
OUTPUT_DIR: Path = BASE_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

# ── Slugs (output folder names) ─────────────────────────────────────────────────
def slugify(text: str) -> str:
    """
    Filesystem-safe folder name for a keyword.

    Up to 60 chars the slug is unchanged from earlier versions (existing
    output folders keep matching). Longer keywords used to be cut at 60
    chars, so two different keywords sharing a 60-char prefix collided and
    reused each other's cached script/video — they now get a short hash of
    the full keyword appended, unless a legacy folder already exists.
    """
    import hashlib
    import re as _re
    base = _re.sub(r"[^\w\s-]", "", text.lower())
    base = _re.sub(r"[\s]+", "_", base.strip())
    if len(base) <= 60:
        return base
    legacy = base[:60]
    if (OUTPUT_DIR / legacy).exists():
        return legacy
    digest = hashlib.sha1(text.strip().lower().encode("utf-8")).hexdigest()[:8]
    return f"{base[:51]}_{digest}"


# ── API credentials ────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")
PEXELS_API_KEY: str = os.environ.get("PEXELS_API_KEY", "")
YOUTUBE_API_KEY: str = os.environ.get("YOUTUBE_API_KEY", "")   # Data API key (research)
YOUTUBE_CLIENT_SECRETS: Path = BASE_DIR / os.environ.get(
    "YOUTUBE_CLIENT_SECRETS_FILE", "client_secrets.json"
)
YOUTUBE_TOKEN_FILE: Path = BASE_DIR / "token.json"

# ── Channel identity ───────────────────────────────────────────────────────────
CHANNEL_NICHE: str = "Tech, AI, and How-to tutorials"

# ── Claude ─────────────────────────────────────────────────────────────────────
CLAUDE_MODEL: str = "claude-sonnet-4-6"

# ── TTS ────────────────────────────────────────────────────────────────────────
# Default switched from en-US-GuyNeural to en-US-AndrewNeural — Microsoft's
# newer "multilingual" neural voices (Andrew/Brian/Ava/Emma) are widely
# documented as noticeably more natural/less flat than the older Guy/Jenny
# voices this project shipped with originally. Override with TTS_VOICE in
# .env; run `edge-tts --list-voices` to browse the full set.
TTS_VOICE: str = os.environ.get("TTS_VOICE", "en-US-AndrewMultilingualNeural")
# edge-tts prosody — a slightly faster, slightly brighter delivery reads as
# more energetic/engaged than flat default settings for narration-style
# YouTube content. "+0%"/"+0Hz" restores the old flat default.
TTS_RATE: str = os.environ.get("TTS_RATE", "+6%")
TTS_PITCH: str = os.environ.get("TTS_PITCH", "+0Hz")

# ── Optional premium TTS (ElevenLabs) ────────────────────────────────────────────
# If set, voice.py uses ElevenLabs instead of edge-tts — meaningfully more
# natural/human-sounding, at a per-character cost. Leave unset to keep using
# the free edge-tts path; nothing else changes either way.
ELEVENLABS_API_KEY: str = os.environ.get("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID: str = os.environ.get("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")  # "Rachel" — a natural default

# ── Video dimensions ───────────────────────────────────────────────────────────
VIDEO_WIDTH: int = 1920
VIDEO_HEIGHT: int = 1080
VIDEO_FPS: int = 30
CLIPS_PER_KEYWORD: int = 12

# ── Script pacing ──────────────────────────────────────────────────────────────
# v3: dropped from 10 to 6 minutes (audit root cause: 10 min of narration
# played against generic/looping stock B-roll asked for a retention curve no
# faceless format could sustain — a 55%-retention 6-minute video beats a
# 20%-retention 10-minute video on every metric YouTube's algorithm rewards).
# Override with TARGET_VIDEO_MINUTES in .env once real watch-time data
# justifies going longer again.
TARGET_VIDEO_MINUTES: int = int(os.environ.get("TARGET_VIDEO_MINUTES", "6"))
WORDS_PER_MINUTE: int = 150
TARGET_WORD_COUNT: int = WORDS_PER_MINUTE * TARGET_VIDEO_MINUTES  # ≈ 900 at the new default

# ── YouTube upload limits ──────────────────────────────────────────────────────
# v3: capped from 6 to 1 upload/day by default. Up to 6 same-day uploads,
# always immediately public, is exactly the fingerprint YouTube's spam/
# quality classifiers are tuned to suppress on a new/small channel (v2
# audit root cause #8). Override with MAX_UPLOADS_PER_DAY in .env once the
# channel has enough history to justify a faster cadence.
MAX_UPLOADS_PER_DAY: int = int(os.environ.get("MAX_UPLOADS_PER_DAY", "1"))
YOUTUBE_CATEGORY_ID: str = "28"   # Science & Technology
# "public" | "private" | "unlisted" | "scheduled" (default — private now,
# automatically flips public at the computed publish_at time via YouTube's
# own publishAt field). Existing installs that already set YOUTUBE_PRIVACY
# explicitly to "public"/"private"/"unlisted" in .env keep that exact
# literal behavior unchanged — "scheduled" only applies to new/default
# installs that never set this var, per the v2 audit's recommendation to
# stop publishing instantly-public on a brand-new channel.
YOUTUBE_PRIVACY: str = os.environ.get("YOUTUBE_PRIVACY", "scheduled")

# ── Telegram Bot ───────────────────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN: str = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID:   str = os.environ.get("TELEGRAM_CHAT_ID", "")

# ── Google Sheets ──────────────────────────────────────────────────────────────
GOOGLE_SHEET_ID: str = os.environ.get("GOOGLE_SHEET_ID", "")

# ── Logging ────────────────────────────────────────────────────────────────────
LOG_FILE: Path = BASE_DIR / "log.txt"


def setup_logging() -> None:
    """Configure root logger to write to both console and log.txt.

    Every handler gets a RedactingFilter so API keys / tokens embedded in
    third-party error messages (e.g. googleapiclient's HttpError, which
    includes the full request URL with ``key=``) are masked before they
    reach the console or log.txt.
    """
    from security import RedactingFilter
    from logging.handlers import RotatingFileHandler

    handlers: list[logging.Handler] = [
        logging.StreamHandler(),
        # Rotate at 5 MB, keep 3 old files — log.txt previously grew unbounded.
        RotatingFileHandler(str(LOG_FILE), maxBytes=5_000_000, backupCount=3, encoding="utf-8"),
    ]
    redactor = RedactingFilter()
    for h in handlers:
        h.addFilter(redactor)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )
    # basicConfig is a no-op if the root logger was already configured
    # (e.g. by uvicorn) — make sure the redactor still sits on every handler.
    for h in logging.getLogger().handlers:
        if not any(isinstance(f, RedactingFilter) for f in h.filters):
            h.addFilter(redactor)
    # Suppress verbose googleapiclient cache warning (harmless, just noisy)
    logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)
