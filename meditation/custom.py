"""
Custom video briefs: the user types their own theme ("Kyoto temple garden in rain at night"), and
optionally its mood, purpose and how many real clips to use. The closest built-in theme lends its
sound recipe, colour grade and production style; the brief itself decides what the video is about.
"""
from __future__ import annotations

import re

from meditation.themes import THEMES

MOODS = ("night", "day", "dusk", "warm_indoor", "mystical")
PURPOSES = ("sleep", "relaxation", "meditation", "focus")

# Words in a brief that point at a built-in theme (its sound, grade and style).
_HINTS: dict[str, tuple[str, ...]] = {
    "heavy_rain_thunder": ("thunder", "storm", "thunderstorm", "lightning"),
    "rain_sleep": ("rain", "rainy", "drizzle", "monsoon", "raindrops"),
    "cozy_fireplace": ("fireplace", "fire", "cabin", "cozy", "candle", "candles", "hearth", "christmas"),
    "ocean_waves": ("ocean", "sea", "waves", "beach", "coast", "shore", "tide", "island"),
    "waterfall_stream": ("waterfall", "stream", "river", "creek", "brook"),
    "night_sky": ("stars", "starry", "aurora", "galaxy", "milky", "moon", "nightscape"),
    "forest_focus": ("forest", "woods", "trees", "jungle", "study", "focus", "concentration"),
    "tibetan_bowls": ("tibetan", "bowls", "monastery", "himalaya", "temple", "zen"),
    "chakra_healing": ("chakra", "lotus", "aura"),
    "healing_frequency": ("hz", "frequency", "solfeggio"),
    "scenic_4k": ("aerial", "drone", "mountains", "alps", "fjord", "fjords", "landscape", "scenic", "4k"),
    "anxiety_relief": ("anxiety", "stress", "lavender", "unwind"),
    "deep_sleep": ("sleep", "night", "insomnia"),
}


def clean_brief(raw: dict | None) -> dict | None:
    """Validated custom brief, or None when there is none. Raises ValueError for bad values."""
    if not isinstance(raw, dict):
        return None
    text = " ".join(str(raw.get("text") or "").split())[:120]
    clips = raw.get("clips")
    mood = str(raw.get("mood") or "").strip()
    purpose = str(raw.get("purpose") or "").strip()
    if mood and mood not in MOODS:
        raise ValueError(f"mood must be one of {', '.join(MOODS)}")
    if purpose and purpose not in PURPOSES:
        raise ValueError(f"purpose must be one of {', '.join(PURPOSES)}")
    if clips not in (None, ""):
        try:
            clips = int(clips)
        except (TypeError, ValueError):
            raise ValueError("clips must be a number from 4 to 40") from None
        if not 4 <= clips <= 40:
            raise ValueError("clips must be a number from 4 to 40")
    else:
        clips = None
    if not text and clips is None:
        return None
    if text and not re.search(r"[A-Za-zঀ-৿]", text):
        raise ValueError("the custom theme needs some words")
    return {"text": text, "mood": mood, "purpose": purpose, "clips": clips}


def base_theme(brief: dict) -> str:
    """The built-in theme closest to the brief: the most hint words in its text, then its purpose."""
    words = set(re.findall(r"[a-z0-9]+", (brief.get("text") or "").lower()))
    purpose = brief.get("purpose") or ""
    best, best_score = "", 0.0
    for key, hints in _HINTS.items():
        th = THEMES.get(key)
        if not th:
            continue
        score = len(words & set(hints)) + (0.5 if purpose and th.get("purpose") == purpose else 0.0)
        if brief.get("mood") and th.get("mood") == brief["mood"]:
            score += 0.25
        if score > best_score:
            best, best_score = key, score
    if best:
        return best
    return {"sleep": "deep_sleep", "focus": "forest_focus", "meditation": "tibetan_bowls"}.get(purpose, "scenic_4k")


def research_note(brief: dict) -> str:
    """Prompt text that makes the brief the fixed subject of the video."""
    parts = [f"The channel owner asked for THIS exact video: \"{brief['text']}\". Keep that subject, place and "
             "atmosphere as the angle - research the best way to present it, do not replace it."]
    if brief.get("mood"):
        parts.append(f"Lighting/mood: {brief['mood']}.")
    if brief.get("purpose"):
        parts.append(f"Purpose: {brief['purpose']}.")
    return " ".join(parts)


def apply_to_theme(th: dict, brief: dict | None) -> dict:
    """Theme dict with the brief's mood/purpose applied (a copy; built-in themes are never changed)."""
    out = dict(th)
    if brief:
        if brief.get("mood"):
            out["mood"] = brief["mood"]
        if brief.get("purpose"):
            out["purpose"] = brief["purpose"]
    return out
