"""
Persistent channel settings — stored in channel_settings.json.
Overrides config.py defaults at runtime for niche, seed topics,
pipeline config, and auto-reply behaviour.
"""
import json
import logging

from jsonio import atomic_write_text as _atomic_write_text
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SETTINGS_FILE = Path(__file__).parent / "channel_settings.json"

DEFAULTS: dict[str, Any] = {
    # Channel identity
    "channel_niche":            "AI, technology, and productivity tools",
    "channel_description":      "We create AI & tech tutorials that help people work smarter.",
    "seed_topics": [
        "artificial intelligence", "AI tools", "machine learning tutorial",
        "ChatGPT tips", "Python automation", "AI productivity",
        "how to use AI", "tech explained",
    ],
    # Pipeline config
    "default_count":      1,
    "voice_style":        "professional",   # professional | casual | enthusiastic
    "dry_run_default":    False,
    "publish_delay_hours": 2,
    # Auto-reply config
    "auto_reply_enabled":       True,
    "auto_reply_max_per_video": 5,
    "auto_reply_tone":          "friendly",  # friendly | professional | witty
    "auto_reply_on_upload":     True,
    # Short generation config
    "auto_short_on_upload":     False,
    "short_hook_style":         "question",  # question | statistic | bold-claim
    # Cost budget
    "monthly_budget_usd":       50.0,
    # Competitor Intelligence Engine — list of channel IDs / @handles / URLs
    # to track. Empty by default: this is a human-curated list (the audit's
    # own recommendation — don't auto-discover competitors, since the
    # "aspire to beat" vs "same faceless-automation format" distinction
    # needs a human call).
    "competitor_channel_ids":       [],
    # Which of MY channels each tracked competitor is for: {competitor_id: my_channel_id}.
    # Unlisted competitors belong to the main pipeline's channel.
    "competitor_owner":             {},
    "competitor_scan_interval_hours": 12,
    # Automatic competitor scans on/off ("Scan Now" always works). Each scan uses
    # YouTube API quota and Claude credit for the deep analysis of breakout videos.
    "competitor_scan_enabled":        True,
    # Content policy — extra phrases that always send a topic/video to review
    "content_policy_extra_blocklist": [],
    # Burned-in caption look: classic | bold_yellow | boxed | minimal
    "caption_style":                "classic",
    # Google Drive backups: share each backup folder with "anyone with the link"?
    "drive_share_public":           False,
}


def load() -> dict:
    """Load settings, filling missing keys with defaults."""
    if not SETTINGS_FILE.exists():
        return dict(DEFAULTS)
    try:
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return {**DEFAULTS, **saved}
    except Exception as exc:
        logger.warning(f"Could not load channel_settings.json: {exc}")
        return dict(DEFAULTS)


def save(settings: dict) -> None:
    """Merge *settings* onto the CURRENT settings (not the defaults) and persist.

    Callers send partial updates — the Settings page doesn't include the
    budget or the competitor list, the budget endpoint sends only the
    budget. Merging onto DEFAULTS used to silently reset every key the
    caller didn't send (budget back to $50, tracked competitors wiped).
    """
    merged = {**load(), **{k: v for k, v in settings.items() if k in DEFAULTS}}
    _atomic_write_text(SETTINGS_FILE, json.dumps(merged, indent=2))
    logger.info("Channel settings saved.")


def get(key: str, default: Any = None) -> Any:
    return load().get(key, default)
