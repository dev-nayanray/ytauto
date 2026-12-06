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

_CONFIG_PROBLEMS: list[tuple[str, str]] = []   # (level, message) found while parsing


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    """Integer env var with bounds — a typo no longer crashes every import with ValueError."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        _CONFIG_PROBLEMS.append(("error", f"{name}={raw!r} is not a whole number — using {default}"))
        return default
    if not lo <= val <= hi:
        _CONFIG_PROBLEMS.append(("error", f"{name}={val} is outside {lo}–{hi} — using {default}"))
        return default
    return val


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
def is_placeholder(value: str) -> bool:
    """True for the sample values copied from .env.example (e.g. sk-ant-api03-XXXX…)."""
    return "XXXXXXXX" in (value or "").upper() or (value or "").strip() in (
        "1234567890:XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX", "123456789")


def _secret(name: str) -> str:
    """A key from the environment, or "" when unset / still the .env.example placeholder."""
    value = os.environ.get(name, "").strip()
    if is_placeholder(value):
        _CONFIG_PROBLEMS.append(("warning", f"{name} is still the example placeholder — add your real key in ⚙ Settings"))
        return ""
    return value


ANTHROPIC_API_KEY: str = _secret("ANTHROPIC_API_KEY")
PEXELS_API_KEY: str = _secret("PEXELS_API_KEY")
YOUTUBE_API_KEY: str = _secret("YOUTUBE_API_KEY")   # Data API key (research)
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
ELEVENLABS_API_KEY: str = _secret("ELEVENLABS_API_KEY")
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
TARGET_VIDEO_MINUTES: int = _int_env("TARGET_VIDEO_MINUTES", 6, 1, 60)
WORDS_PER_MINUTE: int = 150
TARGET_WORD_COUNT: int = WORDS_PER_MINUTE * TARGET_VIDEO_MINUTES  # ≈ 900 at the new default

# ── YouTube upload limits ──────────────────────────────────────────────────────
# v3: capped from 6 to 1 upload/day by default. Up to 6 same-day uploads,
# always immediately public, is exactly the fingerprint YouTube's spam/
# quality classifiers are tuned to suppress on a new/small channel (v2
# audit root cause #8). Override with MAX_UPLOADS_PER_DAY in .env once the
# channel has enough history to justify a faster cadence.
MAX_UPLOADS_PER_DAY: int = _int_env("MAX_UPLOADS_PER_DAY", 1, 1, 20)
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
TELEGRAM_BOT_TOKEN: str = _secret("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID:   str = _secret("TELEGRAM_CHAT_ID")

# ── Google Sheets ──────────────────────────────────────────────────────────────
GOOGLE_SHEET_ID: str = os.environ.get("GOOGLE_SHEET_ID", "")

# ── Validation ─────────────────────────────────────────────────────────────────

_VALID_PRIVACY = {"scheduled", "public", "private", "unlisted"}


def validate_config(for_pipeline: bool = True) -> list[tuple[str, str]]:
    """
    Check the configuration once at startup. Returns [(level, message)],
    level "error" (the pipeline can't work) or "warning" (a feature is off).
    master.py refuses to start on errors; the dashboard shows all of them on
    /api/health instead of failing halfway through a run.
    """
    import re as _re
    problems = list(_CONFIG_PROBLEMS)
    need = "error" if for_pipeline else "warning"
    if not ANTHROPIC_API_KEY:
        problems.append((need, "ANTHROPIC_API_KEY is not set — scripts, titles and SEO can't be generated"))
    if not PEXELS_API_KEY:
        problems.append((need, "PEXELS_API_KEY is not set — no stock footage can be downloaded"))
    if YOUTUBE_PRIVACY not in _VALID_PRIVACY:
        problems.append(("error", f"YOUTUBE_PRIVACY={YOUTUBE_PRIVACY!r} must be one of {sorted(_VALID_PRIVACY)}"))
    if not _re.fullmatch(r"[+-]\d{1,3}%", TTS_RATE):
        problems.append(("error", f"TTS_RATE={TTS_RATE!r} must look like +6% or -10%"))
    if not _re.fullmatch(r"[+-]\d{1,3}Hz", TTS_PITCH):
        problems.append(("error", f"TTS_PITCH={TTS_PITCH!r} must look like +0Hz"))
    if not YOUTUBE_CLIENT_SECRETS.exists() and not YOUTUBE_TOKEN_FILE.exists():
        problems.append(("warning", f"{YOUTUBE_CLIENT_SECRETS.name} and token.json are missing — uploads will fail"))
    if not YOUTUBE_API_KEY:
        problems.append(("warning", "YOUTUBE_API_KEY is not set — research/competitor scans use fallbacks"))
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        problems.append(("warning", "Telegram is not configured — no alerts will be sent"))
    token = os.environ.get("DASHBOARD_TOKEN", "")
    if token and len(token) < 16:
        problems.append(("warning", "DASHBOARD_TOKEN is shorter than 16 characters — use a long random value"))
    if shutil.which(FFMPEG_EXE) is None and not Path(FFMPEG_EXE).exists():
        problems.append((need, "ffmpeg was not found on PATH — videos can't be assembled"))
    try:
        import channel_settings
        budget = float(channel_settings.get("monthly_budget_usd", 50.0) or 0)
        if budget <= 0:
            problems.append(("error", "monthly_budget_usd must be greater than 0"))
    except Exception:
        pass
    return problems


# ── Logging ────────────────────────────────────────────────────────────────────
LOG_FILE: Path = BASE_DIR / "log.txt"


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        import json as _json
        out = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:
            out["exc"] = record.exc_text
        return _json.dumps(out, ensure_ascii=False)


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
    # LOG_FORMAT=json → one JSON object per line in log.txt (easy to grep /
    # ship to a log service); the console stays human-readable.
    if os.environ.get("LOG_FORMAT", "").lower() == "json":
        handlers[1].setFormatter(_JsonFormatter())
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


# AI spend guard: every Claude request is checked against the on/off switches and daily limits
# (Costs page -> AI switches). Tests turn it off with AI_GUARD_DISABLED=1.
if os.environ.get("AI_GUARD_DISABLED") != "1":
    try:
        import ai_guard as _ai_guard
        _ai_guard.install()
    except Exception:  # never stop the app over the guard
        pass

