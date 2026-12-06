"""
Meditation-mode settings.

Defaults below; override any of them in meditation_settings.json (created on
first save from the dashboard) or with MEDITATION_* environment variables.
Everything is separate from the main channel: its own YouTube token, output
folder, daily cap, privacy mode and schedule.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_FILE = BASE_DIR / "meditation_settings.json"

# Output resolution presets (16:9). "2k" = 1440p, "4k" = 2160p (UHD).
RESOLUTIONS: dict[str, tuple[int, int]] = {
    "720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440), "2160p": (3840, 2160),
}
RESOLUTION_ALIASES = {"720": "720p", "hd": "720p", "1080": "1080p", "fhd": "1080p", "fullhd": "1080p",
                      "1440": "1440p", "2k": "1440p", "qhd": "1440p", "2160": "2160p", "4k": "2160p", "uhd": "2160p"}
# Quality (x264 CRF) per resolution for the final picture: lower = better / bigger.
RESOLUTION_CRF = {"720p": 20, "1080p": 19, "1440p": 19, "2160p": 20}
# Smart bitrate caps (Mbps): high enough that calm 4K footage stays clean on YouTube (it re-encodes
# everything, so a richer upload keeps more detail), low enough that 8-10 h videos stay a few GB/hour.
RESOLUTION_MAXRATE_MBPS = {"720p": 2.5, "1080p": 6.0, "1440p": 10.0, "2160p": 20.0}
FORMAT_STYLES = ("auto", "ambient_room", "scenic_film", "deep_sleep_music", "quran_recitation")
THUMBNAIL_STYLES = ("auto", "cozy_ambience", "scenic_4k", "deep_sleep", "quran", "classic")
MUSIC_PROVIDERS = ("library", "elevenlabs", "replicate", "ambient")


@dataclass
class MeditationSettings:
    # Length — every video lands between min and max minutes.
    min_minutes: int = 30
    max_minutes: int = 180
    target_minutes: int = 90
    # Claude (research → script → SEO). Without ANTHROPIC_API_KEY a local planner is used.
    use_claude: bool = True
    claude_model: str = "claude-opus-5-5"
    web_research: bool = True            # let Claude search the web for current trends
    # Production archetype: "auto" picks each theme's competitor style, or force one explicitly:
    # "ambient_room" (single cozy scene + weather/glow + optional dim),
    # "scenic_film" (15-40 region-matched 4K clips + location titles),
    # "deep_sleep_music" (dark-graded loops + music + optional dim),
    # "quran_recitation" (Qari audio + ayah-synced Arabic/English subtitles).
    format_style: str = "auto"
    # Visuals: "footage" = REAL filmed video clips (Pexels/Pixabay/vault) chosen per scene,
    #          made into seamless loops — falls back to "animated" when no footage is found;
    # "animated" = code-painted moving scenes chosen by Claude (no keys needed);
    # "photos" = AI / Pexels / generated still images with a slow zoom.
    visual_mode: str = "footage"
    resolution: str = "1080p"            # 720p | 1080p | 1440p (2K) | 2160p (4K)
    scenes_per_video: int = 4
    scenic_clips_count: int = 20         # different real clips per video (4-40); a stock clip is never reused
    vision_verify: bool = True           # verify footage previews with Claude Vision + mood heuristics
    parallax_3d: str = "auto"            # 3D camera move on real footage: off | auto (still-camera clips) | all
    parallax_strength: float = 1.0       # how far the 3D camera moves (0.3-2.0)
    parallax_max_clips: int = 6          # most clips per video that get it (about 1-4 min of rendering each)
    color_grade: bool = True             # apply unified cinematic color grading per theme
    sleep_dim_minutes: int = 0           # 0 = off; gradually dim screen over first N minutes
    black_screen_after: int = 0          # 0 = off; fade smoothly to black screen after N minutes
    thumbnail_style: str = "auto"        # auto | cozy_ambience | scenic_4k | deep_sleep | quran | classic
    ai_hero_thumbnail: bool = False      # optionally generate a bespoke 16:9 AI hero image for thumbnails
    # Visuals (photos mode)
    seconds_per_image: int = 90          # each image stays on screen this long
    motion: str = "slow_zoom"            # slow_zoom | static (static renders ~3x faster)
    fade_seconds: float = 3.0            # fade-through-black between images
    width: int = 1920
    height: int = 1080
    fps: int = 24
    image_source: str = "auto"           # auto (AI → Pexels → generated) | ai | pexels | generated
    max_unique_images: int = 24          # after this many, images repeat (keeps AI cost bounded)
    ai_provider: str = "auto"            # auto | openai | stability
    openai_image_model: str = "gpt-image-1"
    # Audio / Music / SFX Stems
    use_library: bool = True             # mix tracks from music/ (and music/<category>/) when present
    music_provider: str = "library"      # library | elevenlabs | replicate | ambient
    ambient_with_library: bool = True    # keep subtle ambient/SFX bed under library tracks
    ambient_bed_db: float = -14.0        # level of the ambient bed under library music
    sfx_bed_db: float = -6.0             # level of real field-recording SFX stems (rain/fire/ocean)
    music_fade_out_minutes: int = 0      # 0 = full length; >0 = fade music out at min N, keep nature SFX
    loudness_lufs: float = -20.0         # meditation audio sits quieter than speech videos
    binaural: bool = True                # binaural beat in the generated ambient (headphones)
    pure_ambience_no_drone: bool = True  # when real SFX stems exist for rain/nature themes, skip synth drone
    # Fresh AI music (ElevenLabs Music, needs ELEVENLABS_API_KEY on a paid plan) - see meditation/music_ai.py
    ai_music: bool = True                # compose new music per video when the key is set
    ai_music_tracks: int = 2             # new tracks per video (they play in turn, cross-faded)
    ai_music_track_minutes: float = 3.0  # length of each track (1-5 minutes)
    ai_music_price_per_min: float = 0.15 # ElevenLabs music price per minute, for the cost log
    music_avoid_recent: int = 10         # never reuse a music style / track of the last N videos
    ai_music_dir: str = "music_ai"       # library of every AI track made (reused later for free)
    ai_sfx: bool = True                  # make real-sounding nature recordings when sfx/<stem> has too few
    ai_sfx_variants: int = 3             # stop making new recordings for a stem once it has this many
    ai_sfx_cost_usd: float = 0.20        # estimated price of one 30-second ElevenLabs sound effect
    max_cost_per_video_usd: float = 2.0  # paid music / sounds stop when the video has cost this much (0 = no cap)
    # Quran Recitation mode (recommended on a separate YouTube channel)
    quran_surah: int = 0                 # 0 = rotate curated surahs; 1-114 = specific surah
    quran_reciter: str = "Alafasy_128kbps"
    quran_channel_guard: bool = True     # block uploading Quran videos to non-Islamic channel without override
    # Channel / publishing / growth
    output_dir: str = "output_meditation"
    music_dir: str = "music"
    sfx_dir: str = "sfx"
    footage_vault_dir: str = "footage_library"
    token_file: str = "token_meditation.json"
    privacy: str = "scheduled"           # scheduled | public | private | unlisted
    uploads_per_day: int = 1
    category_id: str = "10"              # Music
    themes: list = field(default_factory=list)   # empty = all themes rotate
    channel_name: str = "Calm Waves"     # shown in descriptions
    auto_playlist: bool = True           # auto-add uploaded video to niche YouTube playlist
    generate_short: bool = True          # auto-cut a 45s 9:16 vertical Short from the hero scene
    min_seo_score: int = 90              # a video whose SEO score (0-100) stays below this is held for review
    # Encoding
    preset: str = "veryfast"
    crf: int = 23
    max_bitrate_mbps: float = 0.0        # 0 = automatic smart cap per resolution; >0 = explicit cap (Mbps)

    @property
    def effective_maxrate_mbps(self) -> float:
        if self.max_bitrate_mbps and self.max_bitrate_mbps > 0:
            return float(self.max_bitrate_mbps)
        return float(RESOLUTION_MAXRATE_MBPS.get(self.resolution, 6.0))

    @property
    def video_crf(self) -> int:
        """CRF for the final picture: the resolution's quality target, never worse than `crf`."""
        return min(self.crf, RESOLUTION_CRF.get(self.resolution, 19))

    def apply_resolution(self) -> None:
        self.resolution = RESOLUTION_ALIASES.get(str(self.resolution).strip().lower(),
                                                 str(self.resolution).strip().lower())
        if self.resolution in RESOLUTIONS:
            self.width, self.height = RESOLUTIONS[self.resolution]

    # ── derived paths ──
    @property
    def out_root(self) -> Path:
        p = Path(self.output_dir)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def music_path(self) -> Path:
        p = Path(self.music_dir)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def sfx_path(self) -> Path:
        p = Path(self.sfx_dir)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def footage_vault_path(self) -> Path:
        p = Path(self.footage_vault_dir)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def token_path(self) -> Path:
        p = Path(self.token_file)
        return p if p.is_absolute() else BASE_DIR / p

    def clamp_minutes(self, minutes: float | None) -> float:
        m = float(minutes or self.target_minutes)
        lo, hi = max(1, self.min_minutes), max(self.min_minutes, self.max_minutes)
        return max(lo, min(hi, m))

    def validate(self) -> list[str]:
        problems = []
        if self.min_minutes < 1 or self.max_minutes < self.min_minutes:
            problems.append("min_minutes must be >= 1 and max_minutes >= min_minutes")
        if self.max_minutes > 720:
            problems.append("max_minutes above 720 (12 h) is not supported")
        if self.visual_mode not in ("footage", "animated", "photos"):
            problems.append("visual_mode must be footage, animated or photos")
        if self.format_style not in FORMAT_STYLES:
            problems.append(f"format_style must be one of {', '.join(FORMAT_STYLES)}")
        if self.thumbnail_style not in THUMBNAIL_STYLES:
            problems.append(f"thumbnail_style must be one of {', '.join(THUMBNAIL_STYLES)}")
        if self.music_provider not in MUSIC_PROVIDERS:
            problems.append(f"music_provider must be one of {', '.join(MUSIC_PROVIDERS)}")
        if self.resolution not in RESOLUTIONS:
            problems.append(f"resolution must be one of {', '.join(RESOLUTIONS)}")
        if not 1 <= self.scenes_per_video <= 40:
            problems.append("scenes_per_video must be 1-40")
        if not 0 <= self.ai_music_tracks <= 6:
            problems.append("ai_music_tracks must be 0-6")
        if not 1 <= self.ai_music_track_minutes <= 5:
            problems.append("ai_music_track_minutes must be 1-5")
        if not 0 <= self.music_avoid_recent <= 100:
            problems.append("music_avoid_recent must be 0-100")
        if self.max_cost_per_video_usd < 0 or self.ai_music_price_per_min < 0 or self.ai_sfx_cost_usd < 0:
            problems.append("costs and budgets cannot be negative")
        if self.parallax_3d not in ("off", "auto", "all"):
            problems.append("parallax_3d must be off, auto or all")
        if not 0.3 <= self.parallax_strength <= 2.0:
            problems.append("parallax_strength must be 0.3-2.0")
        if not 0 <= self.parallax_max_clips <= 40:
            problems.append("parallax_max_clips must be 0-40")
        if not 0 <= self.min_seo_score <= 100:
            problems.append("min_seo_score must be 0-100")
        if not 4 <= self.scenic_clips_count <= 40:
            problems.append("scenic_clips_count must be 4-40")
        if self.motion not in ("slow_zoom", "static"):
            problems.append("motion must be slow_zoom or static")
        if self.image_source not in ("auto", "ai", "pexels", "generated"):
            problems.append("image_source must be auto, ai, pexels or generated")
        if self.privacy not in ("scheduled", "public", "private", "unlisted"):
            problems.append("privacy must be scheduled, public, private or unlisted")
        if self.ai_provider not in ("auto", "openai", "stability"):
            problems.append("ai_provider must be auto, openai or stability")
        if self.max_unique_images < 1:
            problems.append("max_unique_images must be at least 1")
        if self.seconds_per_image < 10:
            problems.append("seconds_per_image must be at least 10")
        if self.fade_seconds * 2 >= self.seconds_per_image:
            problems.append("fade_seconds is too long for seconds_per_image")
        if not 0 <= self.quran_surah <= 114:
            problems.append("quran_surah must be 0 (auto) or 1-114")
        return problems


def _coerce(value, current):
    if isinstance(current, bool):
        return str(value).strip().lower() in ("1", "true", "yes", "on") if not isinstance(value, bool) else value
    if isinstance(current, int) and not isinstance(current, bool):
        return int(float(value))
    if isinstance(current, float):
        return float(value)
    if isinstance(current, list):
        return [v.strip() for v in value.split(",") if v.strip()] if isinstance(value, str) else list(value)
    return str(value)


def load() -> MeditationSettings:
    from jsonio import read_json
    s = MeditationSettings()
    data = read_json(SETTINGS_FILE, default={}) or {}
    for f in fields(s):
        if f.name in data:
            try:
                setattr(s, f.name, _coerce(data[f.name], getattr(s, f.name)))
            except (TypeError, ValueError):
                pass
        env = os.environ.get(f"MEDITATION_{f.name.upper()}")
        if env not in (None, ""):
            try:
                setattr(s, f.name, _coerce(env, getattr(s, f.name)))
            except (TypeError, ValueError):
                pass
    s.apply_resolution()
    return s


def save(updates: dict) -> MeditationSettings:
    """Merge *updates* onto the saved settings (unknown keys ignored) and persist."""
    from jsonio import atomic_write_json, read_json
    current = read_json(SETTINGS_FILE, default={}) or {}
    valid = {f.name for f in fields(MeditationSettings)}
    current.update({k: v for k, v in updates.items() if k in valid})
    atomic_write_json(SETTINGS_FILE, current)
    return load()


def as_dict(s: MeditationSettings) -> dict:
    return asdict(s)
