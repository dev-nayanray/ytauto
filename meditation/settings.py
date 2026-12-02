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
    # Visuals: "footage" = REAL filmed video clips (Pexels, needs PEXELS_API_KEY) chosen per scene,
    #          made into seamless loops — falls back to "animated" when no footage is found;
    # "animated" = code-painted moving scenes chosen by Claude (no keys needed);
    # "photos" = AI / Pexels / generated still images with a slow zoom.
    visual_mode: str = "footage"
    resolution: str = "1080p"            # 720p | 1080p | 1440p (2K) | 2160p (4K)
    scenes_per_video: int = 4
    # Visuals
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
    # Music
    use_library: bool = True             # mix tracks from music/ when present
    ambient_with_library: bool = True    # keep the generated ambient bed under library tracks
    ambient_bed_db: float = -14.0        # level of the ambient bed under library music
    loudness_lufs: float = -20.0         # meditation audio sits quieter than speech videos
    binaural: bool = True                # binaural beat in the generated ambient (headphones)
    # Channel / publishing
    output_dir: str = "output_meditation"
    music_dir: str = "music"
    token_file: str = "token_meditation.json"
    privacy: str = "scheduled"           # scheduled | public | private | unlisted
    uploads_per_day: int = 1
    category_id: str = "10"              # Music
    themes: list = field(default_factory=list)   # empty = all themes rotate
    channel_name: str = "Calm Waves"     # shown in descriptions
    # Encoding
    preset: str = "veryfast"
    crf: int = 23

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
        if self.max_minutes > 600:
            problems.append("max_minutes above 600 (10 h) is not supported")
        if self.visual_mode not in ("footage", "animated", "photos"):
            problems.append("visual_mode must be footage, animated or photos")
        if self.resolution not in RESOLUTIONS:
            problems.append(f"resolution must be one of {', '.join(RESOLUTIONS)}")
        if not 2 <= self.scenes_per_video <= 5:
            problems.append("scenes_per_video must be 2-5")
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
