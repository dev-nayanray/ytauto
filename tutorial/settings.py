"""
Tutorial Studio settings (coding-tutorial videos for the main channel).

Saved in tutorial_settings.json (edited from the dashboard); every field can
also be overridden with a TUTORIAL_<FIELD> environment variable.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_FILE = BASE_DIR / "tutorial_settings.json"

RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440)}
LANGUAGES = {"en": "English", "bn": "Bangla (বাংলা)"}
# Professional neural voices (free, Microsoft edge-tts). Multilingual English voices sound
# the most natural; the Bangladesh Bangla voices read mixed Bangla + English tech terms well.
VOICES = {
    "en": {"male": "en-US-AndrewMultilingualNeural", "female": "en-US-AvaMultilingualNeural"},
    "bn": {"male": "bn-BD-PradeepNeural", "female": "bn-BD-NabanitaNeural"},
}


def _default_output_dir() -> str:
    """Next to the meditation videos when those live on a bigger drive (D: is small on this PC)."""
    try:
        from meditation import settings as ms
        med = ms.load().out_root
        if med.is_absolute() and med.anchor.upper() != BASE_DIR.anchor.upper():
            return str(med.parent / "output_tutorial")
    except Exception:
        pass
    return "output_tutorial"


@dataclass
class TutorialSettings:
    language: str = "en"                 # en | bn — narration, on-screen text and subtitles
    voice_gender: str = "male"           # male | female
    speaking_rate: str = "-4%"           # a touch slower than normal = easier to follow
    target_minutes: int = 8              # typical tutorial length
    min_minutes: int = 3
    max_minutes: int = 25
    resolution: str = "1080p"
    fps: int = 30
    practice_pause_s: float = 4.0        # "Your turn!" pause after practice segments
    use_claude: bool = True
    claude_model: str = "claude-opus-5-5"
    output_dir: str = ""                 # empty = automatic (see _default_output_dir)
    privacy: str = "scheduled"           # scheduled | public | private | unlisted
    uploads_per_day: int = 2
    category_id: str = "27"              # Education
    review_before_upload: bool = False   # True = every video waits for Approve & upload
    brand_name: str = ""                 # shown on slides/thumbnails; empty = channel name
    accent_color: str = "#f59e0b"        # brand colour (orange like top teaching channels)

    @property
    def width(self) -> int:
        return RESOLUTIONS.get(self.resolution, RESOLUTIONS["1080p"])[0]

    @property
    def height(self) -> int:
        return RESOLUTIONS.get(self.resolution, RESOLUTIONS["1080p"])[1]

    @property
    def out_root(self) -> Path:
        p = Path(self.output_dir or _default_output_dir())
        return p if p.is_absolute() else BASE_DIR / p

    def voice(self, language: str | None = None) -> str:
        lang = language or self.language
        return VOICES.get(lang, VOICES["en"]).get(self.voice_gender, VOICES["en"]["male"])

    def clamp_minutes(self, minutes: float | None) -> float:
        m = float(minutes or self.target_minutes)
        return max(self.min_minutes, min(self.max_minutes, m))

    def validate(self) -> list[str]:
        problems = []
        if self.language not in LANGUAGES:
            problems.append(f"language must be one of {', '.join(LANGUAGES)}")
        if self.voice_gender not in ("male", "female"):
            problems.append("voice_gender must be male or female")
        if self.resolution not in RESOLUTIONS:
            problems.append(f"resolution must be one of {', '.join(RESOLUTIONS)}")
        if not 1 <= self.min_minutes <= self.max_minutes <= 60:
            problems.append("minutes must satisfy 1 <= min <= max <= 60")
        if self.privacy not in ("scheduled", "public", "private", "unlisted"):
            problems.append("privacy must be scheduled, public, private or unlisted")
        return problems


def _coerce(value, current):
    if isinstance(current, bool):
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        return int(float(value))
    if isinstance(current, float):
        return float(value)
    return str(value)


def load() -> TutorialSettings:
    from jsonio import read_json
    s = TutorialSettings()
    data = read_json(SETTINGS_FILE, default={}) or {}
    for f in fields(s):
        for raw in (data.get(f.name), os.environ.get(f"TUTORIAL_{f.name.upper()}")):
            if raw not in (None, ""):
                try:
                    setattr(s, f.name, _coerce(raw, getattr(s, f.name)))
                except (TypeError, ValueError):
                    pass
    return s


def save(updates: dict) -> TutorialSettings:
    from jsonio import atomic_write_json, read_json
    current = read_json(SETTINGS_FILE, default={}) or {}
    valid = {f.name for f in fields(TutorialSettings)}
    current.update({k: v for k, v in (updates or {}).items() if k in valid})
    atomic_write_json(SETTINGS_FILE, current)
    return load()


def as_dict(s: TutorialSettings) -> dict:
    d = asdict(s)
    d["out_root"] = str(s.out_root)
    d["languages"] = LANGUAGES
    return d
