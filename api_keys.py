"""
API keys & secrets — read/write the .env file from the dashboard, live.

Keys used to be settable only by hand-editing .env and restarting. The
Settings modal posted them to channel_settings.save(), which only keeps
channel keys, so they were silently dropped. This module:

  * writes them to .env (preserving every other line and comment),
  * updates os.environ (pipeline subprocesses inherit it),
  * patches config.<NAME> and every already-imported module that did
    ``from config import <NAME>`` — so the change applies without a restart,
  * never sends a secret back to the browser (only a masked hint),
  * can test a key against its provider.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV_FILE = Path(__file__).parent / ".env"

# One entry per key the Settings modal shows. `secret` keys are masked.
KEYS: list[dict[str, Any]] = [
    {"name": "ANTHROPIC_API_KEY", "label": "Claude (Anthropic) API key", "group": "Required",
     "required": True, "secret": True, "prefix": "sk-ant-", "placeholder": "sk-ant-api03-…",
     "help": "Writes scripts, titles, SEO and plans every meditation video.",
     "url": "https://console.anthropic.com/settings/keys", "testable": True},
    {"name": "PEXELS_API_KEY", "label": "Pexels API key", "group": "Required",
     "required": True, "secret": True, "placeholder": "Paste your Pexels key",
     "help": "Free stock footage and photos (200 requests/hour).",
     "url": "https://www.pexels.com/api/new/", "testable": True},
    {"name": "PIXABAY_API_KEY", "label": "Pixabay API key", "group": "Recommended",
     "secret": True, "placeholder": "Paste your Pixabay key",
     "help": "Free. A second source of real 4K/HD footage, so meditation videos repeat less.",
     "url": "https://pixabay.com/api/docs/", "testable": True},
    {"name": "YOUTUBE_API_KEY", "label": "YouTube Data API key", "group": "Recommended",
     "secret": True, "prefix": "AIza", "placeholder": "AIzaSy…",
     "help": "Keyword competition and trend research. Enable “YouTube Data API v3” first.",
     "url": "https://console.cloud.google.com/apis/credentials", "testable": True},
    {"name": "TTS_VOICE", "label": "Narration voice", "group": "Voice",
     "secret": False, "placeholder": "en-US-AndrewMultilingualNeural",
     "help": "Free edge-tts voice name. Leave empty for the default."},
    {"name": "ELEVENLABS_API_KEY", "label": "ElevenLabs API key", "group": "Voice",
     "secret": True, "placeholder": "Optional — premium voices",
     "help": "Optional. Fresh AI music for every meditation video (paid plan, Starter or higher) and "
             "premium narration voices.",
     "url": "https://elevenlabs.io/app/settings/api-keys", "testable": True},
    {"name": "ELEVENLABS_VOICE_ID", "label": "ElevenLabs voice ID", "group": "Voice",
     "secret": False, "placeholder": "21m00Tcm4TlvDq8ikWAM"},
    {"name": "OPENAI_API_KEY", "label": "OpenAI API key (AI images)", "group": "Optional",
     "secret": True, "prefix": "sk-", "placeholder": "sk-…",
     "help": "Optional. AI-generated meditation images.",
     "url": "https://platform.openai.com/api-keys", "testable": True},
    {"name": "STABILITY_API_KEY", "label": "Stability AI key (AI images)", "group": "Optional",
     "secret": True, "prefix": "sk-", "placeholder": "sk-…",
     "help": "Optional alternative for AI images.",
     "url": "https://platform.stability.ai/account/keys"},
    {"name": "FREESOUND_API_KEY", "label": "Freesound API key (nature sounds)", "group": "Optional",
     "secret": True, "placeholder": "Optional",
     "help": "Optional. Fetches CC0 nature recordings. Freesound's API terms are for non-commercial use: on a "
             "monetised channel prefer ElevenLabs nature sounds or your own CC0 files.",
     "url": "https://freesound.org/apiv2/apply/", "testable": True},
    {"name": "TELEGRAM_BOT_TOKEN", "label": "Telegram bot token", "group": "Optional",
     "secret": True, "placeholder": "123456:ABC…",
     "help": "Optional. Notifications and remote control. Message @BotFather → /newbot.",
     "url": "https://t.me/BotFather", "testable": True},
    {"name": "TELEGRAM_CHAT_ID", "label": "Telegram chat ID", "group": "Optional",
     "secret": False, "placeholder": "e.g. 987654321",
     "help": "Your own Telegram id — only this chat can control the bot. Send any message to your bot "
             "and it appears below to pick, or ask @userinfobot.", "testable": True},
]
_BY_NAME = {k["name"]: k for k in KEYS}
_VALID_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


# ── .env file ───────────────────────────────────────────────────────────────

def _read_env_lines() -> list[str]:
    if not ENV_FILE.exists():
        return []
    return ENV_FILE.read_text(encoding="utf-8").splitlines()


def _quote(value: str) -> str:
    if value == "" or re.fullmatch(r"[A-Za-z0-9_\-.:/+@=,]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _write_env(updates: dict[str, str | None]) -> None:
    """Set (str) or remove (None) keys in .env, keeping all other lines."""
    from jsonio import atomic_write_text
    lines = _read_env_lines()
    done: set[str] = set()
    out: list[str] = []
    for line in lines:
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in updates:
            name = m.group(1)
            if name in done:          # drop duplicate definitions
                continue
            done.add(name)
            if updates[name] is not None:
                out.append(f"{name}={_quote(updates[name])}")
            continue
        out.append(line)
    new = [(n, v) for n, v in updates.items() if n not in done and v is not None]
    if new:
        if out and out[-1].strip():
            out.append("")
        if not any(line.startswith("# ── Added from the dashboard") for line in out):
            out.append("# ── Added from the dashboard Settings ──")
        out.extend(f"{n}={_quote(v)}" for n, v in new)
    atomic_write_text(ENV_FILE, "\n".join(out) + "\n")


# ── live apply ──────────────────────────────────────────────────────────────

def _apply_live(name: str, value: str) -> None:
    """Update os.environ, config and every module holding a copy of the old value."""
    old = os.environ.get(name, "")
    if value:
        os.environ[name] = value
    else:
        os.environ.pop(name, None)
    try:
        import config
        old = getattr(config, name, old)
    except Exception:
        config = None
    for mod in list(sys.modules.values()):
        try:
            d = getattr(mod, "__dict__", None)
            if d is not None and name in d and isinstance(d[name], str) and (
                    d[name] == old or mod is config):
                d[name] = value
        except Exception:
            continue


# ── public API ──────────────────────────────────────────────────────────────

def _is_placeholder(value: str) -> bool:
    from config import is_placeholder
    return is_placeholder(value)


def _mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "•" * len(value)
    return value[:4] + "…" + value[-4:]


def status() -> dict:
    """Every key's state. Secrets are never returned — only a masked hint."""
    items = []
    for spec in KEYS:
        val = os.environ.get(spec["name"], "").strip()
        item = {k: v for k, v in spec.items() if k != "prefix"}
        item["placeholder_value"] = bool(val) and _is_placeholder(val)
        if item["placeholder_value"]:
            val = ""
        item["is_set"] = bool(val)
        item["hint"] = _mask(val) if spec["secret"] else val
        if not spec["secret"]:
            item["value"] = val
        items.append(item)
    missing = [i["name"] for i in items if i.get("required") and not i["is_set"]]
    return {"keys": items, "missing_required": missing, "env_file": str(ENV_FILE),
            "env_exists": ENV_FILE.exists()}


def validate(name: str, value: str) -> str | None:
    """A human-readable problem with *value*, or None if it looks fine."""
    spec = _BY_NAME.get(name)
    if spec is None:
        return f"{name} is not a known setting"
    if not value:
        return None
    if any(c in value for c in "\r\n\0"):
        return "must be a single line"
    if spec["secret"] and " " in value:
        return "contains a space — check you copied the whole key and nothing else"
    if spec["secret"] and _is_placeholder(value):
        return "this is the example value from .env.example — paste your real key"
    prefix = spec.get("prefix")
    if prefix and not value.startswith(prefix):
        return f"should start with “{prefix}” — this doesn't look like the right key"
    return None


def save(updates: dict[str, Any], clear: list[str] | None = None) -> dict:
    """
    Save keys. An empty / missing value leaves the key as it is (so the
    masked form never wipes a secret); names in *clear* are removed.
    Returns {"saved": [...], "cleared": [...], "errors": {name: msg}}.
    """
    errors: dict[str, str] = {}
    to_write: dict[str, str | None] = {}
    for name, raw in (updates or {}).items():
        if name not in _BY_NAME:
            continue
        value = str(raw if raw is not None else "").strip()
        if value.startswith(f"{name}="):         # pasted the whole .env line
            value = value[len(name) + 1:].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1].strip()          # pasted with quotes
        if not value:
            continue
        problem = validate(name, value)
        if problem:
            errors[name] = problem
            continue
        to_write[name] = value
    for name in clear or []:
        if name in _BY_NAME and _VALID_NAME.match(name):
            to_write[name] = None
    if errors:
        return {"saved": [], "cleared": [], "errors": errors}
    if to_write:
        _write_env(to_write)
        for name, value in to_write.items():
            _apply_live(name, value or "")
        logger.info("API settings saved: " + ", ".join(sorted(to_write)))
    return {"saved": sorted(n for n, v in to_write.items() if v is not None),
            "cleared": sorted(n for n, v in to_write.items() if v is None),
            "errors": {}}


def test(name: str, value: str | None = None) -> tuple[bool, str]:
    """Check a key against its provider. Uses the saved key when *value* is empty."""
    import requests
    value = (value or "").strip() or os.environ.get(name, "").strip()
    if not value or (_BY_NAME.get(name, {}).get("secret") and _is_placeholder(value)):
        return False, "No key entered or saved yet"
    problem = validate(name, value)
    if problem:
        return False, problem
    try:
        if name == "ANTHROPIC_API_KEY":
            r = requests.get("https://api.anthropic.com/v1/models?limit=1", timeout=15,
                             headers={"x-api-key": value, "anthropic-version": "2023-06-01"})
            if r.ok:
                if value == os.environ.get(name, ""):
                    try:   # the saved key works → clear an old "credit exhausted" flag
                        from cost_tracker import record_anthropic_success
                        record_anthropic_success()
                    except Exception:
                        pass
                return True, "Key works — Claude is ready"
            if r.status_code == 401:
                return False, "Anthropic rejected this key (invalid or revoked)"
            if r.status_code == 403:
                return False, "Key has no permission — check your Anthropic workspace/billing"
        elif name == "PEXELS_API_KEY":
            r = requests.get("https://api.pexels.com/v1/search", timeout=15,
                             params={"query": "nature", "per_page": 1},
                             headers={"Authorization": value})
            if r.ok:
                return True, "Key works — stock footage ready"
            if r.status_code in (401, 403):
                return False, "Pexels rejected this key"
        elif name == "YOUTUBE_API_KEY":
            r = requests.get("https://www.googleapis.com/youtube/v3/videos", timeout=15,
                             params={"part": "id", "chart": "mostPopular", "maxResults": 1,
                                     "key": value})
            if r.ok:
                return True, "Key works — YouTube research ready"
            try:
                msg = r.json()["error"]["message"]
            except Exception:
                msg = r.text[:160]
            return False, f"YouTube: {msg}"
        elif name == "PIXABAY_API_KEY":
            r = requests.get("https://pixabay.com/api/videos/", timeout=15,
                             params={"key": value, "q": "nature", "per_page": 3})
            if r.ok:
                return True, "Key works — Pixabay footage ready"
            if r.status_code in (400, 401, 403):
                return False, "Pixabay rejected this key"
        elif name == "FREESOUND_API_KEY":
            r = requests.get("https://freesound.org/apiv2/search/text/", timeout=15,
                             params={"query": "rain", "page_size": 1, "token": value})
            if r.ok:
                return True, "Key works — Freesound ready (non-commercial API terms)"
            if r.status_code in (401, 403):
                return False, "Freesound rejected this key"
        elif name == "ELEVENLABS_API_KEY":
            r = requests.get("https://api.elevenlabs.io/v1/user", timeout=15,
                             headers={"xi-api-key": value})
            if r.ok:
                return True, "Key works — ElevenLabs ready"
            if r.status_code in (401, 403):
                return False, "ElevenLabs rejected this key"
        elif name == "OPENAI_API_KEY":
            r = requests.get("https://api.openai.com/v1/models", timeout=15,
                             headers={"Authorization": f"Bearer {value}"})
            if r.ok:
                return True, "Key works — AI images ready"
            if r.status_code == 401:
                return False, "OpenAI rejected this key"
        elif name == "TELEGRAM_BOT_TOKEN":
            r = requests.get(f"https://api.telegram.org/bot{value}/getMe", timeout=15)
            if r.ok:
                bot = r.json().get("result", {}).get("username", "?")
                return True, (f"Bot @{bot} works. Next: open Telegram, send /start to @{bot}, "
                              "then set your chat ID below.")
            return False, "Telegram rejected this token — copy it again from @BotFather"
        elif name == "TELEGRAM_CHAT_ID":
            token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
            if not token or _is_placeholder(token):
                return False, "Save a real bot token first"
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=15,
                              json={"chat_id": value, "text": "✅ ytauto is connected to this chat."})
            if r.ok:
                return True, "Test message sent — check Telegram"
            if r.status_code in (400, 403):
                return False, ("Telegram can't message this chat. Open your bot in Telegram and press "
                               "Start (send /start) first, and check the ID is yours.")
        else:
            return True, "Saved (no online test for this setting)"
        return False, f"Provider answered HTTP {r.status_code} — try again in a minute"
    except requests.RequestException as exc:
        return False, f"Could not reach the provider: {type(exc).__name__}"
