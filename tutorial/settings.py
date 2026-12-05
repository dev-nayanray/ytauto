"""
Tutorial Studio settings (coding-tutorial videos for the main channel).

Saved in tutorial_settings.json (edited from the dashboard); every field can
also be overridden with a TUTORIAL_<FIELD> environment variable.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_FILE = BASE_DIR / "tutorial_settings.json"

RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440)}
LANGUAGES = {"en": "English", "bn": "Bangla (বাংলা)"}
VIDEO_STYLES = {"roleplay": "Role-play cartoon (Mentor + Learner)", "slides": "Classic slides (one narrator)"}
CHARACTER_STYLES = {"modern_human": "Modern illustrated humans", "ai_illustrated": "AI-illustrated portraits"}
VOICE_PROVIDERS = {"edge": "Microsoft neural voices (free)", "elevenlabs": "ElevenLabs (needs ELEVENLABS_API_KEY)"}
# Professional neural voices (free, Microsoft edge-tts). Multilingual English voices sound
# the most natural; the Bangladesh Bangla voices read mixed Bangla + English tech terms well.
VOICES = {
    "en": {"male": "en-US-AndrewMultilingualNeural", "female": "en-US-AvaMultilingualNeural"},
    "bn": {"male": "bn-BD-PradeepNeural", "female": "bn-BD-NabanitaNeural"},
}
# Used for the Learner when both characters have the same gender, so the two still sound different.
ALTERNATE_VOICES = {
    "en": {"male": "en-US-BrianMultilingualNeural", "female": "en-US-EmmaMultilingualNeural"},
    "bn": {"male": "bn-IN-BashkarNeural", "female": "bn-IN-TanishaaNeural"},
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
    voice_gender: str = "male"           # voice of the Mentor (the single narrator in classic style)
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
    # Role-play cartoon
    video_style: str = "roleplay"        # roleplay | slides
    character_style: str = "modern_human"  # modern_human | ai_illustrated
    mentor_name: str = "Rafi"
    learner_name: str = "Maya"
    # Voices of the two characters (classic style only uses the Mentor's)
    voice_provider: str = "edge"         # edge | elevenlabs
    learner_voice_gender: str = "female"
    learner_speaking_rate: str = "+0%"   # a touch quicker than the Mentor = younger character
    mentor_pitch: str = "+0Hz"           # edge voices only, e.g. "-2Hz"
    learner_pitch: str = "+0Hz"          # edge voices only, e.g. "+6Hz"
    voice_polish: bool = True            # light high-pass + gentle compression on the voices
    elevenlabs_model: str = "eleven_multilingual_v2"
    elevenlabs_mentor_voice: str = "JBFqnCBsd6RMkjVDRZzb"
    elevenlabs_learner_voice: str = "EXAVITQu4vr4xnSDxMaL"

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

    def voices(self, language: str | None = None) -> dict[str, str]:
        """{"mentor": voice, "learner": voice} — always two clearly different voices."""
        lang = language or self.language
        table = VOICES.get(lang, VOICES["en"])
        mentor = table.get(self.voice_gender, table["male"])
        gender = self.learner_voice_gender if self.learner_voice_gender in table else "female"
        learner = table[gender]
        if learner == mentor:
            learner = ALTERNATE_VOICES.get(lang, ALTERNATE_VOICES["en"])[gender]
        return {"mentor": mentor, "learner": learner}

    def clamp_minutes(self, minutes: float | None) -> float:
        m = float(minutes or self.target_minutes)
        return max(self.min_minutes, min(self.max_minutes, m))

    def validate(self) -> list[str]:
        problems = []
        if self.language not in LANGUAGES:
            problems.append(f"language must be one of {', '.join(LANGUAGES)}")
        if self.voice_gender not in ("male", "female"):
            problems.append("voice_gender must be male or female")
        if self.learner_voice_gender not in ("male", "female"):
            problems.append("learner_voice_gender must be male or female")
        if self.video_style not in VIDEO_STYLES:
            problems.append(f"video_style must be one of {', '.join(VIDEO_STYLES)}")
        if self.character_style not in CHARACTER_STYLES:
            problems.append(f"character_style must be one of {', '.join(CHARACTER_STYLES)}")
        if self.voice_provider not in VOICE_PROVIDERS:
            problems.append(f"voice_provider must be one of {', '.join(VOICE_PROVIDERS)}")
        if self.resolution not in RESOLUTIONS:
            problems.append(f"resolution must be one of {', '.join(RESOLUTIONS)}")
        if not 1 <= self.min_minutes <= self.max_minutes <= 60:
            problems.append("minutes must satisfy 1 <= min <= max <= 60")
        if self.privacy not in ("scheduled", "public", "private", "unlisted"):
            problems.append("privacy must be scheduled, public, private or unlisted")
        for name in ("mentor_name", "learner_name"):
            if not 1 <= len(getattr(self, name).strip()) <= 24:
                problems.append(f"{name} must be 1-24 characters")
        for name in ("speaking_rate", "learner_speaking_rate"):
            if not _is_percent(getattr(self, name)):
                problems.append(f"{name} must look like '+0%' or '-4%'")
        for name in ("mentor_pitch", "learner_pitch"):
            if not re.fullmatch(r"[+-]?\d{1,3}Hz", str(getattr(self, name)).strip()):
                problems.append(f"{name} must look like '+0Hz' or '-2Hz'")
        return problems


def _is_percent(value: str) -> bool:
    return bool(re.fullmatch(r"[+-]?\d{1,2}%", str(value).strip()))


def safe_name(value) -> str:
    """A character name as it may appear on screen and in the subtitles: no subtitle mark
    ({, } and \\ are override tags in subtitle files), no control characters, at most 24 characters."""
    return re.sub(r"[{}\\\x00-\x1f]", "", str(value or "")).strip()[:24]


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
    s.mentor_name, s.learner_name = safe_name(s.mentor_name), safe_name(s.learner_name)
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
    d["video_styles"] = VIDEO_STYLES
    d["character_styles"] = CHARACTER_STYLES
    d["voice_providers"] = VOICE_PROVIDERS
    d["roleplay_voices"] = s.voices()
    d["voices"] = VOICES
    d["alternate_voices"] = ALTERNATE_VOICES
    return d
