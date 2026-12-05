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


# ── themes modelled on the top channels of each niche (see the research in the docs) ──
THEMES.update({
    "heavy_rain_thunder": {
        "label": "Heavy Rain & Thunder",
        "purpose": "sleep",
        "title_hooks": ["Heavy Rain & Thunder for Sleep", "Thunderstorm Sounds for Sleeping", "Deep Sleep Tonight – Heavy Rain"],
        "image_queries": ["thunderstorm", "heavy rain", "storm clouds", "lightning night"],
        "ai_prompt": "dramatic thunderstorm over a dark forest at night, heavy rain, distant lightning, moody, "
                     "cinematic, ultra detailed, no people, no text",
        "base_hz": 87.31, "chord": [0, 7, 12], "beat_hz": 2.0,
        "textures": {"rain": 0.8, "wind": 0.25}, "bowls": 0.0,
        "palette": [(12, 16, 24), (34, 44, 58), (80, 92, 110), (190, 200, 215)],
    },
    "cozy_fireplace": {
        "label": "Cozy Fireplace & Night Rain",
        "purpose": "sleep",
        "title_hooks": ["Cozy Fireplace & Rain Sounds", "Fireplace Crackle & Night Rain", "Cozy Cabin Ambience"],
        "image_queries": ["fireplace", "cozy cabin", "snow window", "candles cozy"],
        "ai_prompt": "cozy wooden cabin interior at night, crackling fireplace, warm lamp light, rain on the big "
                     "window, soft blankets, cinematic, ultra detailed, no people, no text",
        "base_hz": 103.83, "chord": [0, 4, 7, 11], "beat_hz": 3.0,
        "textures": {"rain": 0.45, "wind": 0.08}, "bowls": 0.0,
        "palette": [(30, 14, 8), (90, 40, 18), (200, 110, 50), (250, 210, 150)],
    },
    "night_sky": {
        "label": "Night Sky & Stars",
        "purpose": "sleep",
        "title_hooks": ["Nightscapes 4K – Stars & Sleep Music", "Starry Night Sky for Deep Sleep", "Milky Way Sleep Music"],
        "image_queries": ["milky way", "starry night", "night sky", "aurora"],
        "ai_prompt": "milky way over snowy mountains, star-filled night sky, calm lake reflection, cinematic, "
                     "ultra detailed, no people, no text",
        "base_hz": 98.0, "chord": [0, 7, 14, 19], "beat_hz": 2.5,
        "textures": {"wind": 0.08}, "bowls": 0.0,
        "palette": [(4, 6, 20), (18, 24, 64), (60, 70, 140), (200, 210, 250)],
    },
    "waterfall_stream": {
        "label": "Waterfall & Forest Stream",
        "purpose": "relaxation",
        "title_hooks": ["Waterfall Sounds for Relaxation", "Forest Stream & Real Nature Sounds", "Peaceful Waterfall 4K"],
        "image_queries": ["waterfall", "forest stream", "mountain river", "creek"],
        "ai_prompt": "lush green forest waterfall flowing over mossy rocks, soft light, mist, cinematic, ultra "
                     "detailed, no people, no text",
        "base_hz": 123.47, "chord": [0, 7, 12, 16], "beat_hz": 8.0,
        "textures": {"stream": 0.75}, "bowls": 0.0,
        "palette": [(10, 40, 30), (30, 90, 70), (110, 170, 140), (220, 240, 230)],
    },
    "scenic_4k": {
        "label": "Scenic Relaxation Film",
        "purpose": "relaxation",
        "title_hooks": ["4K Scenic Relaxation Film", "Breathtaking Nature 4K with Calming Music", "Amazing Places 4K"],
        "image_queries": ["aerial landscape", "mountains aerial", "coastline aerial", "tropical island"],
        "ai_prompt": "breathtaking aerial view of mountains, lakes and coastline at golden hour, cinematic, ultra "
                     "detailed, no people, no text",
        "base_hz": 130.81, "chord": [0, 4, 7, 14], "beat_hz": 10.0,
        "textures": {"wind": 0.1}, "bowls": 0.0,
        "palette": [(20, 40, 70), (60, 110, 150), (220, 170, 110), (250, 235, 210)],
    },
    "healing_frequency": {
        "label": "432 Hz Frequency Meditation",
        "purpose": "meditation",
        "title_hooks": ["432 Hz Deep Meditation", "528 Hz Positive Energy Music", "Solfeggio Frequency Meditation"],
        "image_queries": ["sun rays", "golden light", "calm water sunset", "lotus"],
        "ai_prompt": "soft golden light rays over calm water at sunrise, floating light particles, serene, "
                     "spiritual, cinematic, ultra detailed, no people, no text",
        "base_hz": 216.0, "chord": [0, 7, 12], "beat_hz": 7.0,       # 216 Hz = 432 Hz an octave lower
        "textures": {}, "bowls": 0.5,
        "palette": [(40, 20, 10), (130, 80, 30), (230, 180, 90), (255, 240, 200)],
    },
    "quran_recitation": {
        "label": "Quran Recitation",
        "purpose": "spiritual",
        "title_hooks": ["Peaceful Quran Recitation", "Emotional Quran Recitation for Peace", "Soothing Quran Tilawat"],
        "image_queries": ["mosque night sky", "crescent moon desert", "islamic architecture twilight", "calm desert dusk"],
        "ai_prompt": "serene islamic mosque silhouette at twilight under a crescent moon and starry sky, "
                     "deep indigo and warm gold lantern light, respectful, cinematic, ultra detailed, no people, no text",
        "base_hz": 110.0, "chord": [0, 7, 12], "beat_hz": 0.0,
        "textures": {}, "bowls": 0.0,
        "palette": [(6, 16, 28), (18, 48, 66), (180, 145, 70), (245, 230, 185)],
    },
})

# Real-footage search ideas per theme — every theme has its OWN visual world, so videos
# of different themes never look alike. footage.py shuffles these per video and never
# reuses a clip that an earlier video used.
FOOTAGE: dict[str, list[str]] = {
    "deep_sleep": ["moon clouds night", "calm lake night", "foggy forest night", "moonlight ocean",
                   "snow falling night", "night clouds timelapse", "dark ocean waves night", "full moon"],
    "rain_sleep": ["rain on window", "raindrops window night", "rainy forest", "rain on leaves",
                   "rain puddle", "rain on lake", "rain drops plants", "rainy day window"],
    "anxiety_relief": ["calm lake sunrise", "lavender field", "clouds timelapse", "wheat field wind",
                       "flower meadow breeze", "mountain mist sunrise", "dandelion field", "calm river morning"],
    "tibetan_bowls": ["himalaya mountains", "monastery mountains", "prayer flags", "buddha statue",
                      "incense smoke", "mountain clouds timelapse", "temple candles", "singing bowl"],
    "ocean_waves": ["ocean waves beach", "waves crashing rocks", "tropical beach aerial", "sea waves sunset",
                    "turquoise water waves", "waves on sand", "ocean horizon", "beach palm trees"],
    "forest_focus": ["forest sunlight rays", "green forest path", "forest canopy", "mossy forest",
                     "bamboo forest", "trees wind leaves", "fern forest", "autumn forest"],
    "chakra_healing": ["lotus flower", "galaxy nebula", "sun rays clouds", "water ripples light",
                       "meditation candles", "milky way", "light bokeh", "crystal light"],
    "heavy_rain_thunder": ["thunderstorm lightning", "heavy rain", "storm clouds timelapse", "rain storm night",
                           "lightning night sky", "heavy rain forest", "rain on roof", "storm sea"],
    "cozy_fireplace": ["fireplace", "fireplace burning wood", "cozy cabin winter", "snow falling window",
                       "fire flames", "candles cozy room", "cabin snow night", "wood stove fire"],
    "night_sky": ["milky way timelapse", "night sky stars timelapse", "aurora borealis", "stars mountains night",
                  "star trails", "moon rising", "night sky lake reflection", "galaxy sky"],
    "waterfall_stream": ["waterfall", "forest waterfall", "mountain stream", "river rocks water",
                         "creek forest", "waterfall aerial", "river flowing", "jungle waterfall"],
    "scenic_4k": ["aerial mountains", "aerial coastline", "drone landscape", "tropical island aerial",
                  "mountain lake aerial", "desert dunes aerial", "canyon aerial", "glacier aerial",
                  "rice terraces aerial", "fjord aerial"],
    "healing_frequency": ["sun rays forest", "calm ocean sunset", "clouds sky timelapse", "lotus pond",
                          "light rays water", "golden hour field", "sunrise clouds", "water reflection"],
    "quran_recitation": ["mosque sunset silhouette", "desert dunes twilight", "crescent moon sky",
                         "islamic dome architecture", "starry desert night", "lantern light night",
                         "clouds twilight sky", "calm mountain dusk"],
}

# Competitor-aligned production metadata per theme:
#   mood           – expected lighting ("night" | "dusk" | "day" | "warm_indoor" | "mystical")
#   format_style   – default archetype ("ambient_room" | "scenic_film" | "deep_sleep_music" | "quran_recitation")
#   color_grade    – FFmpeg color-grading preset
#   thumbnail_style– visual template ("cozy_ambience" | "scenic_4k" | "deep_sleep" | "quran")
#   playlist       – target YouTube playlist name
#   music_categories – matching subfolders in music/<category>/ (empty = pure soundscape by default)
#   sfx_stems      – matching real field-recording stems in sfx/<stem>/
THEME_PROFILES: dict[str, dict] = {
    "deep_sleep": {
        "mood": "night", "format_style": "deep_sleep_music", "color_grade": "night_indigo",
        "thumbnail_style": "deep_sleep", "playlist": "Deep Sleep Music",
        "music_categories": ["piano", "ambient_pads"], "sfx_stems": ["night_wind", "rain_window"],
    },
    "rain_sleep": {
        "mood": "night", "format_style": "ambient_room", "color_grade": "rain_moody",
        "thumbnail_style": "cozy_ambience", "playlist": "Rain Sounds",
        "music_categories": [], "sfx_stems": ["rain_window", "heavy_rain"],
    },
    "heavy_rain_thunder": {
        "mood": "night", "format_style": "ambient_room", "color_grade": "storm_blue",
        "thumbnail_style": "cozy_ambience", "playlist": "Rain Sounds",
        "music_categories": [], "sfx_stems": ["heavy_rain", "distant_thunder"],
    },
    "cozy_fireplace": {
        "mood": "warm_indoor", "format_style": "ambient_room", "color_grade": "cozy_warm",
        "thumbnail_style": "cozy_ambience", "playlist": "Rain Sounds",
        "music_categories": ["piano"], "sfx_stems": ["fireplace_crackle", "rain_window"],
    },
    "night_sky": {
        "mood": "night", "format_style": "deep_sleep_music", "color_grade": "night_indigo",
        "thumbnail_style": "deep_sleep", "playlist": "Deep Sleep Music",
        "music_categories": ["ambient_pads", "piano"], "sfx_stems": ["night_wind"],
    },
    "ocean_waves": {
        "mood": "dusk", "format_style": "scenic_film", "color_grade": "twilight_teal",
        "thumbnail_style": "scenic_4k", "playlist": "Ocean & Nature",
        "music_categories": ["piano", "ambient_pads"], "sfx_stems": ["ocean_waves"],
    },
    "waterfall_stream": {
        "mood": "day", "format_style": "scenic_film", "color_grade": "forest_emerald",
        "thumbnail_style": "scenic_4k", "playlist": "Ocean & Nature",
        "music_categories": [], "sfx_stems": ["forest_stream", "birds_forest"],
    },
    "scenic_4k": {
        "mood": "day", "format_style": "scenic_film", "color_grade": "cinematic_nature",
        "thumbnail_style": "scenic_4k", "playlist": "4K Scenic Films",
        "music_categories": ["cinematic_orchestral", "piano"], "sfx_stems": ["night_wind"],
    },
    "forest_focus": {
        "mood": "day", "format_style": "scenic_film", "color_grade": "forest_emerald",
        "thumbnail_style": "scenic_4k", "playlist": "Ocean & Nature",
        "music_categories": ["piano", "ambient_pads"], "sfx_stems": ["forest_stream", "birds_forest"],
    },
    "anxiety_relief": {
        "mood": "dusk", "format_style": "deep_sleep_music", "color_grade": "golden_hour",
        "thumbnail_style": "deep_sleep", "playlist": "Deep Sleep Music",
        "music_categories": ["piano", "handpan", "ambient_pads"], "sfx_stems": ["forest_stream"],
    },
    "tibetan_bowls": {
        "mood": "warm_indoor", "format_style": "deep_sleep_music", "color_grade": "golden_hour",
        "thumbnail_style": "deep_sleep", "playlist": "Deep Sleep Music",
        "music_categories": ["tibetan_bowls", "ambient_pads"], "sfx_stems": ["night_wind"],
    },
    "chakra_healing": {
        "mood": "mystical", "format_style": "deep_sleep_music", "color_grade": "twilight_teal",
        "thumbnail_style": "deep_sleep", "playlist": "Deep Sleep Music",
        "music_categories": ["ambient_pads", "tibetan_bowls"], "sfx_stems": [],
    },
    "healing_frequency": {
        "mood": "dusk", "format_style": "deep_sleep_music", "color_grade": "golden_hour",
        "thumbnail_style": "deep_sleep", "playlist": "Deep Sleep Music",
        "music_categories": ["handpan", "ambient_pads", "piano"], "sfx_stems": ["night_wind"],
    },
    "quran_recitation": {
        "mood": "dusk", "format_style": "quran_recitation", "color_grade": "sacred_night",
        "thumbnail_style": "quran", "playlist": "Quran Recitation",
        "music_categories": [], "sfx_stems": [],
    },
}

for _key, _ideas in FOOTAGE.items():
    THEMES[_key]["footage"] = _ideas
for _key, _prof in THEME_PROFILES.items():
    THEMES[_key].update(_prof)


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
