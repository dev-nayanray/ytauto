"""
Meditation themes: what a video looks and sounds like.

Each theme pairs image prompts/queries with a matching sound recipe:
  base_hz     – root note of the drone (Hz)
  chord       – intervals above the root, in semitones
  beat_hz     – binaural beat (delta 1–4 sleep, theta 4–8 meditation,
                alpha 8–12 relaxation, low beta 12–15 focus)
  textures    – rain | ocean | wind | stream (filtered noise) — blended under the drone
  bowls       – singing-bowl strikes per minute (0 = none)
  palette     – colours for the locally generated artwork fallback
"""
from __future__ import annotations

import random

THEMES: dict[str, dict] = {
    "deep_sleep": {
        "label": "Deep Sleep",
        "purpose": "sleep",
        "title_hooks": ["Fall Asleep Fast", "Deep Sleep Music", "Sleep Instantly"],
        "image_queries": ["night sky stars", "moonlight lake", "calm night ocean", "aurora night"],
        "ai_prompt": "serene night landscape, moonlight over a still lake, soft stars, deep blue tones, "
                     "dreamy, peaceful, cinematic, ultra detailed, no people, no text",
        "base_hz": 110.0, "chord": [0, 7, 12, 19], "beat_hz": 2.0,
        "textures": {"rain": 0.25}, "bowls": 0.0,
        "palette": [(8, 12, 38), (24, 36, 92), (70, 60, 140), (180, 170, 230)],
    },
    "rain_sleep": {
        "label": "Rain Sounds for Sleep",
        "purpose": "sleep",
        "title_hooks": ["Gentle Rain Sounds", "Rain for Sleeping", "Soft Rain & Calm Music"],
        "image_queries": ["rain window", "rainy forest", "rain drops leaves", "misty rainy mountains"],
        "ai_prompt": "gentle rain falling on a misty forest, soft green and grey tones, calm, cozy, "
                     "cinematic, ultra detailed, no people, no text",
        "base_hz": 98.0, "chord": [0, 7, 15], "beat_hz": 3.0,
        "textures": {"rain": 0.7}, "bowls": 0.0,
        "palette": [(20, 32, 30), (45, 70, 62), (110, 130, 120), (200, 210, 205)],
    },
    "anxiety_relief": {
        "label": "Calm Anxiety Relief",
        "purpose": "relaxation",
        "title_hooks": ["Calm Your Mind", "Release Stress & Tension", "Peaceful Relaxing Music"],
        "image_queries": ["calm lake sunrise", "zen garden", "soft clouds sky", "lavender field"],
        "ai_prompt": "tranquil lake at sunrise, soft pastel sky, gentle mist, calm reflections, "
                     "soothing, cinematic, ultra detailed, no people, no text",
        "base_hz": 130.81, "chord": [0, 4, 7, 11], "beat_hz": 10.0,
        "textures": {"stream": 0.3}, "bowls": 0.5,
        "palette": [(60, 70, 110), (140, 120, 170), (230, 170, 160), (250, 225, 200)],
    },
    "tibetan_bowls": {
        "label": "Tibetan Singing Bowls",
        "purpose": "meditation",
        "title_hooks": ["Tibetan Singing Bowls", "Healing Bowl Meditation", "Deep Meditation Bowls"],
        "image_queries": ["himalaya mountains", "buddhist temple", "candles meditation", "mountain monastery"],
        "ai_prompt": "himalayan mountains at golden hour, distant monastery, prayer flags, warm light, "
                     "spiritual, peaceful, cinematic, ultra detailed, no people, no text",
        "base_hz": 136.1, "chord": [0, 7, 12], "beat_hz": 6.0,
        "textures": {"wind": 0.15}, "bowls": 2.0,
        "palette": [(40, 20, 10), (120, 60, 20), (210, 140, 60), (250, 220, 160)],
    },
    "ocean_waves": {
        "label": "Ocean Waves Meditation",
        "purpose": "relaxation",
        "title_hooks": ["Ocean Waves", "Calming Sea Sounds", "Relaxing Ocean Meditation"],
        "image_queries": ["ocean waves beach", "tropical beach sunset", "calm sea horizon", "ocean aerial"],
        "ai_prompt": "calm ocean waves at sunset, turquoise water, soft golden light, wide horizon, "
                     "peaceful, cinematic, ultra detailed, no people, no text",
        "base_hz": 116.54, "chord": [0, 5, 7, 12], "beat_hz": 8.0,
        "textures": {"ocean": 0.6}, "bowls": 0.0,
        "palette": [(10, 40, 70), (20, 110, 140), (240, 170, 110), (250, 230, 200)],
    },
    "forest_focus": {
        "label": "Forest Focus",
        "purpose": "focus",
        "title_hooks": ["Deep Focus Music", "Study & Concentration", "Forest Ambience for Focus"],
        "image_queries": ["forest sunlight", "green forest path", "mossy forest", "bamboo forest"],
        "ai_prompt": "sunlit forest with soft rays through tall trees, lush green moss, calm atmosphere, "
                     "cinematic, ultra detailed, no people, no text",
        "base_hz": 146.83, "chord": [0, 7, 14], "beat_hz": 14.0,
        "textures": {"stream": 0.35, "wind": 0.1}, "bowls": 0.0,
        "palette": [(15, 40, 20), (40, 90, 45), (120, 160, 80), (220, 230, 170)],
    },
    "chakra_healing": {
        "label": "Chakra Healing",
        "purpose": "meditation",
        "title_hooks": ["Chakra Meditation", "Balance Your Energy", "Full Chakra Meditation Music"],
        "image_queries": ["galaxy nebula", "lotus flower water", "sunrise light rays", "starry cosmos"],
        "ai_prompt": "glowing lotus flower floating on still water under a cosmic nebula sky, violet and "
                     "gold light, mystical, peaceful, cinematic, ultra detailed, no people, no text",
        "base_hz": 128.0, "chord": [0, 7, 12, 16], "beat_hz": 7.0,
        "textures": {}, "bowls": 1.0,
        "palette": [(30, 10, 50), (90, 40, 140), (200, 90, 160), (250, 210, 120)],
    },
}


def pick_theme(name: str | None = None, allowed: list | None = None, recent: list | None = None,
               rng: random.Random | None = None) -> tuple[str, dict]:
    """A named theme, or a rotating one that avoids the most recently used."""
    if name:
        if name not in THEMES:
            raise ValueError(f"unknown theme {name!r} — choose from {', '.join(THEMES)}")
        return name, THEMES[name]
    pool = [t for t in (allowed or THEMES) if t in THEMES] or list(THEMES)
    fresh = [t for t in pool if t not in (recent or [])[-max(1, len(pool) - 1):]] or pool
    key = (rng or random).choice(fresh)
    return key, THEMES[key]
