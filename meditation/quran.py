"""
Dedicated Quran Recitation production engine (competitor archetype: Mishary Alafasy,
Islam Sobhi, Omar Hisham Al Arabi, Raad Al Kurdi, Maher Al Muaiqly, Abdul Basit).

Produces respectful, copyright-clean recitation videos:
  - Fetches official Arabic Uthmani script + English translation (Saheeh International)
    from AlQuran.cloud API (cached in work/quran/)
  - Downloads per-ayah recitations from EveryAyah (authentic Qari audio, ZERO background music)
  - Concatenates ayahs with gentle breath pauses and loudness-normalises cleanly
  - Generates an exact ayah-synchronized ASS subtitle track (Arabic + English + Surah header)
    with soft fade-in/fade-out transitions
  - Includes a channel-separation guard so Quran videos are not accidentally published
    to a non-Islamic meditation channel (e.g. chakra/432Hz) unless explicitly allowed.
"""
from __future__ import annotations

import json
import logging
import random
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

ALQURAN_API = "https://api.alquran.cloud/v1/surah/{num}/editions/quran-uthmani,en.sahih"
EVERYAYAH_URL = "https://everyayah.com/data/{reciter}/{surah:03d}{ayah:03d}.mp3"

# Authentic Qari reciters available on EveryAyah (matched to competitor spreadsheet)
RECITERS: dict[str, str] = {
    "Alafasy_128kbps": "Mishary Rashid Alafasy",
    "Abdurrahmaan_As-Sudais_192kbps": "Abdul Rahman Al Sudais",
    "MaherAlMuaiqly128kbps": "Maher Al Muaiqly",
    "Yasser_Ad-Dussary_128kbps": "Yasser Al Dosari",
    "Abdul_Basit_Murattal_192kbps": "Abdul Basit Abdus Samad",
    "Minshawy_Murattal_128kbps": "Muhammad Siddiq Al-Minshawi",
    "Husary_128kbps": "Mahmoud Khalil Al-Husary",
}

# Popular peaceful / emotional Surahs with strong worldwide search demand
CURATED_SURAHS: list[tuple[int, str, str]] = [
    (55, "Surah Ar-Rahman", "The Most Merciful"),
    (67, "Surah Al-Mulk", "The Sovereignty"),
    (36, "Surah Yasin", "Heart of the Quran"),
    (56, "Surah Al-Waqiah", "The Inevitable"),
    (18, "Surah Al-Kahf", "The Cave"),
    (19, "Surah Maryam", "Mary"),
    (76, "Surah Al-Insan", "The Human"),
    (73, "Surah Al-Muzzammil", "The Enshrouded One"),
    (78, "Surah An-Naba", "The Tidings"),
    (87, "Surah Al-Ala", "The Most High"),
    (93, "Surah Ad-Duha", "The Morning Hours"),
]

_ISLAMIC_CHANNEL_HINTS = (
    "quran", "tilawat", "recitation", "islam", "islamic", "surah", "ayah",
    "alafasy", "muslim", "deen", "sakina", "sakinah", "masjid", "dua", "dhikr",
)


@dataclass
class QuranAudioPackage:
    surah_number: int
    surah_name: str
    surah_english: str
    reciter_id: str
    reciter_name: str
    audio_path: Path
    ass_path: Path
    duration_s: float
    ayah_count: int
    credits: list[str] = field(default_factory=list)


def pick_surah(surah_num: int = 0, seed: str = "") -> tuple[int, str, str]:
    """Return (number, transliterated_name, english_meaning)."""
    if 1 <= surah_num <= 114:
        for num, name, eng in CURATED_SURAHS:
            if num == surah_num:
                return num, name, eng
        return surah_num, f"Surah {surah_num}", ""
    return random.Random(seed or "quran").choice(CURATED_SURAHS)


def reciter_display_name(reciter_id: str) -> str:
    return RECITERS.get(reciter_id, reciter_id.replace("_", " "))


def check_quran_channel_safety(channel_title: str, channel_niche: str = "") -> tuple[bool, str]:
    """
    Guard against mixing Quran Recitation into an unrelated meditation/432Hz channel.
    Returns (safe, message).
    """
    hay = f"{channel_title} {channel_niche}".lower()
    if any(k in hay for k in _ISLAMIC_CHANNEL_HINTS):
        return True, "Islamic/Quran channel detected"
    return (
        False,
        f"Channel '{channel_title or 'current channel'}' looks like a general meditation/sleep channel, "
        "not a dedicated Quran channel. Mixing Quran recitation with 432Hz/chakra content hurts YouTube "
        "audience targeting. Connect a dedicated Quran channel (or disable quran_channel_guard in settings to override).",
    )


def _probe_duration(path: Path) -> float:
    from config import FFPROBE_EXE
    out = subprocess.run(
        [FFPROBE_EXE, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(json.loads(out.stdout or "{}").get("format", {}).get("duration") or 0.0)
    except ValueError:
        return 0.0


def fetch_surah_text(surah_num: int, cache_dir: Path, session=None) -> tuple[str, str, list[dict]]:
    """Fetch Arabic Uthmani + English Saheeh translation for *surah_num* (cached)."""
    cache_file = cache_dir / f"surah_{surah_num:03d}.json"
    if cache_file.exists():
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        return data["name"], data["english"], data["ayahs"]
    import requests
    http = session or requests
    r = http.get(ALQURAN_API.format(num=surah_num), timeout=25)
    r.raise_for_status()
    editions = r.json().get("data") or []
    if len(editions) < 2:
        raise RuntimeError(f"AlQuran API returned unexpected editions for Surah {surah_num}")
    ar_ed, en_ed = editions[0], editions[1]
    name = ar_ed.get("englishName") or f"Surah {surah_num}"
    if not name.lower().startswith("surah"):
        name = f"Surah {name}"
    english = ar_ed.get("englishNameTranslation") or ""
    ayahs = []
    for ar_a, en_a in zip(ar_ed.get("ayahs") or [], en_ed.get("ayahs") or []):
        ayahs.append({
            "number": int(ar_a["numberInSurah"]),
            "arabic": str(ar_a.get("text") or "").strip(),
            "english": str(en_a.get("text") or "").strip(),
        })
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"name": name, "english": english, "ayahs": ayahs},
                                     ensure_ascii=False, indent=2), encoding="utf-8")
    return name, english, ayahs


def _ass_ts(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def write_ayah_subtitles(ayah_timings: list[dict], surah_name: str, reciter_name: str,
                         dest: Path, width: int = 1920, height: int = 1080) -> Path:
    """Write a dignified, softly-fading ASS subtitle file with Arabic + English translation."""
    ar_size = max(44, int(height * 0.056))
    en_size = max(28, int(height * 0.032))
    hdr_size = max(22, int(height * 0.022))
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 1\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Arabic,Amiri,{ar_size},&H00F2E9D8,&H00F2E9D8,&H64060A12,&H80000000,"
        f"0,0,0,0,100,100,0,0,1,2.2,1.5,5,110,110,{int(height * 0.12)},1\n"
        f"Style: English,Segoe UI,{en_size},&H00E8EEF5,&H00E8EEF5,&H64060A12,&H80000000,"
        f"0,0,0,0,100,100,0.4,0,1,1.8,1.2,2,140,140,{int(height * 0.14)},1\n"
        f"Style: Header,Georgia,{hdr_size},&H008CC8E8,&H008CC8E8,&H64060A12,&H80000000,"
        f"0,0,0,0,100,100,1.2,0,1,1.2,0.8,8,80,80,{int(height * 0.06)},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    total_end = ayah_timings[-1]["end"] if ayah_timings else 0.0
    if total_end > 0:
        title_line = _ass_escape(f"{surah_name}  •  {reciter_name}")
        lines.append(f"Dialogue: 0,0:00:01.00,{_ass_ts(total_end)},Header,,0,0,0,,{{\\fad(800,800)}}{title_line}\n")
    for item in ayah_timings:
        st, en = _ass_ts(item["start"]), _ass_ts(item["end"])
        ar = _ass_escape(item["arabic"])
        en_txt = _ass_escape(f"{item['number']}. {item['english']}")
        lines.append(f"Dialogue: 1,{st},{en},Arabic,,0,0,0,,{{\\fad(350,350)}}{ar}\n")
        lines.append(f"Dialogue: 1,{st},{en},English,,0,0,0,,{{\\fad(350,350)}}{en_txt}\n")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(lines), encoding="utf-8")
    return dest


def build_quran_package(surah_num: int, reciter_id: str, work: Path, s,
                        target_seconds: float | None = None, seed: str = "",
                        session=None) -> QuranAudioPackage:
    """
    Download ayah audio + text for *surah_num*, build seamless recitation soundtrack
    (optionally repeating cleanly if *target_seconds* exceeds one pass), and write
    synchronized Arabic/English ASS subtitles.
    """
    import requests
    from assemble import _ffmpeg

    qdir = work / "quran"
    qdir.mkdir(parents=True, exist_ok=True)
    num, fallback_name, fallback_eng = pick_surah(surah_num, seed=seed)
    reciter = reciter_id if reciter_id in RECITERS else "Alafasy_128kbps"
    rname = reciter_display_name(reciter)
    http = session or requests.Session()

    sname, seng, ayahs = fetch_surah_text(num, qdir, session=http)
    sname = sname or fallback_name
    seng = seng or fallback_eng

    # Download each ayah audio file (cached) and probe exact durations
    pause_wav = qdir / "pause.wav"
    if not pause_wav.exists():
        _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.65",
                "-c:a", "pcm_s16le", str(pause_wav))

    ayah_files: list[tuple[dict, Path, float]] = []
    for a in ayahs:
        anum = a["number"]
        mp3 = qdir / f"{num:03d}{anum:03d}.mp3"
        if not (mp3.exists() and mp3.stat().st_size > 1000):
            url = EVERYAYAH_URL.format(reciter=reciter, surah=num, ayah=anum)
            r = http.get(url, timeout=30)
            r.raise_for_status()
            mp3.write_bytes(r.content)
        dur = _probe_duration(mp3)
        if dur > 0.2:
            ayah_files.append((a, mp3, dur))
    if not ayah_files:
        raise RuntimeError(f"No ayah audio files downloaded for {sname}")

    # Convert each ayah MP3 to uniform stereo 44.1k WAV for click-free concat + build exact timings
    pass_dur = sum(d + 0.65 for _, _, d in ayah_files)
    repeats = 1
    if target_seconds and target_seconds > pass_dur * 1.35:
        repeats = max(1, int(round(target_seconds / max(1.0, pass_dur))))

    concat_entries: list[Path] = []
    timings: list[dict] = []
    cursor = 1.5  # gentle 1.5s intro silence
    intro_wav = qdir / "intro_silence.wav"
    if not intro_wav.exists():
        _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1.5",
                "-c:a", "pcm_s16le", str(intro_wav))
    concat_entries.append(intro_wav)

    for rep in range(repeats):
        for a, mp3, dur in ayah_files:
            wav = mp3.with_suffix(".wav")
            if not wav.exists():
                _ffmpeg("-i", str(mp3), "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(wav))
            timings.append({
                "number": a["number"],
                "arabic": a["arabic"],
                "english": a["english"],
                "start": cursor,
                "end": cursor + dur,
            })
            concat_entries.append(wav)
            concat_entries.append(pause_wav)
            cursor += dur + 0.65

    concat_txt = qdir / "concat.txt"
    concat_txt.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in concat_entries), encoding="utf-8")
    out_audio = work / "soundtrack.m4a"
    if not out_audio.exists():
        _ffmpeg("-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-af", "highpass=f=60,loudnorm=I=-16:TP=-1.5:LRA=9",
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", str(out_audio))

    ass_path = write_ayah_subtitles(timings, sname, rname, qdir / "ayahs.ass",
                                    width=getattr(s, "width", 1920), height=getattr(s, "height", 1080))
    return QuranAudioPackage(
        surah_number=num, surah_name=sname, surah_english=seng,
        reciter_id=reciter, reciter_name=rname,
        audio_path=out_audio, ass_path=ass_path,
        duration_s=cursor, ayah_count=len(ayah_files),
        credits=[f"Quran recitation by {rname} (EveryAyah.com)", "Quran text & translation: AlQuran.cloud (Saheeh International)"],
    )
