"""
Competitor-grade audio engine for meditation, sleep, rain ambience, and scenic videos.

3-Bus Architecture:
  Bus 1 – Music (categorized library music/<category>/, optional AI music via
          ElevenLabs or Replicate, or backwards-compatible root music/* files)
  Bus 2 – Real Field-Recording SFX Stems (sfx/<stem>/: rain_window, heavy_rain,
          distant_thunder, fireplace_crackle, ocean_waves, forest_stream,
          night_wind, birds_forest) — optionally auto-fetched from Freesound CC0
  Bus 3 – Warm Ambient & Binaural Pad (FFT-shaped pink/brown textures, warm
          low-passed drone chord, optional singing bowls & binaural beat;
          automatically muted for pure nature ambience when real SFX stems exist)

Supports true sleep progression: when `music_fade_out_minutes > 0`, Bus 1 gently
fades out over 5 minutes while Bus 2 (rain/ocean/fireplace) continues for the
rest of the night. Final mix is loudness-normalised (-20 LUFS) and encoded as AAC.
"""
from __future__ import annotations

import json
import logging
import os
import random
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

SR = 44_100
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}

MUSIC_CATEGORIES = ("piano", "ambient_pads", "handpan", "cinematic_orchestral", "tibetan_bowls")
SFX_STEMS = (
    "rain_window", "heavy_rain", "distant_thunder", "fireplace_crackle",
    "ocean_waves", "forest_stream", "night_wind", "birds_forest",
)

_FREESOUND_QUERIES: dict[str, str] = {
    "rain_window": "rain on window loop calm",
    "heavy_rain": "heavy rain steady ambience",
    "distant_thunder": "distant rolling thunder rain",
    "fireplace_crackle": "fireplace crackling wood fire",
    "ocean_waves": "calm ocean waves beach loop",
    "forest_stream": "forest stream creek water",
    "night_wind": "gentle night wind forest",
    "birds_forest": "soft morning forest birds ambience",
}


@dataclass
class MusicResult:
    path: Path
    duration_s: float
    library_tracks: list[str] = field(default_factory=list)
    ambient: bool = True
    sfx_stems: list[str] = field(default_factory=list)
    music_categories_used: list[str] = field(default_factory=list)
    provider: str = "ambient"
    music_fade_out_minutes: int = 0


# ── folder scaffolding & asset discovery ────────────────────────────────────────

def ensure_library_dirs(s) -> None:
    """Create categorized music/ and sfx/ directories (idempotent, non-destructive)."""
    for cat in MUSIC_CATEGORIES:
        (s.music_path / cat).mkdir(parents=True, exist_ok=True)
    for stem in SFX_STEMS:
        (s.sfx_path / stem).mkdir(parents=True, exist_ok=True)
    m_readme = s.music_path / "README.txt"
    if not m_readme.exists():
        m_readme.write_text(
            "Drop royalty-free / original music tracks into the matching mood folders:\n"
            "  piano/                – soft felt piano for Deep Sleep, Cozy Cabin, Scenic\n"
            "  ambient_pads/         – warm ambient synth pads for Deep Sleep, Night Sky, Frequencies\n"
            "  handpan/              – handpan / kalimba for 432 Hz / 528 Hz & Anxiety Relief\n"
            "  cinematic_orchestral/ – lush strings/piano for 4K Scenic Relaxation Films\n"
            "  tibetan_bowls/        – authentic singing bowl recordings\n",
            encoding="utf-8",
        )
    s_readme = s.sfx_path / "README.txt"
    if not s_readme.exists():
        s_readme.write_text(
            "Drop real CC0 / royalty-free field recordings (.wav/.mp3/.flac) into each stem folder:\n"
            + "\n".join(f"  {st}/" for st in SFX_STEMS)
            + "\nOr set FREESOUND_API_KEY in .env to auto-fetch CC0 stems on demand.\n",
            encoding="utf-8",
        )


def library_tracks(music_dir: Path, categories: list[str] | None = None) -> list[Path]:
    """
    Find audio files in *music_dir*.
    When *categories* is given (e.g. ['piano', 'ambient_pads']), prioritize files in
    those subfolders; if none are found there, fall back to root-level audio files
    (never mixing unrelated subfolders like tibetan_bowls into a rain video).
    """
    if not music_dir.exists():
        return []
    if categories is None:
        return sorted(p for p in music_dir.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file())
    if len(categories) == 0:
        return []
    found: list[Path] = []
    for cat in categories:
        sub = music_dir / cat
        if sub.exists():
            found.extend(sorted(p for p in sub.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file()))
    if found:
        return found
    # Fall back to loose files dropped directly into music/ root (backwards compat)
    return sorted(p for p in music_dir.iterdir() if p.suffix.lower() in AUDIO_EXTS and p.is_file())


def sfx_tracks(sfx_dir: Path, stems: list[str] | None = None) -> dict[str, list[Path]]:
    """Return {stem_name: [audio_paths]} for existing real field recordings."""
    if not sfx_dir or not sfx_dir.exists():
        return {}
    wanted = list(stems) if stems is not None else list(SFX_STEMS)
    out: dict[str, list[Path]] = {}
    for st in wanted:
        folder = sfx_dir / st
        if folder.exists():
            files = sorted(p for p in folder.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file())
            if files:
                out[st] = files
    return out


def available_assets(s, theme: dict | None = None) -> dict:
    """
    Inspect what real audio assets actually exist for *theme* right now.
    Used by director.py to ground Claude's scripts & SEO so it NEVER promises
    instruments or sound effects that aren't actually in the rendered audio.
    """
    cats = (theme or {}).get("music_categories")
    wanted_stems = (theme or {}).get("sfx_stems") or []
    music_by_cat: dict[str, int] = {}
    if getattr(s, "use_library", True) and s.music_path.exists():
        check_cats = MUSIC_CATEGORIES if cats is None else cats
        for c in check_cats:
            sub = s.music_path / c
            if sub.exists():
                cnt = sum(1 for p in sub.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file())
                if cnt:
                    music_by_cat[c] = cnt
        root_cnt = sum(1 for p in s.music_path.iterdir() if p.suffix.lower() in AUDIO_EXTS and p.is_file())
        if root_cnt and (cats is None or len(cats) > 0):
            music_by_cat["general_library"] = root_cnt
    stems_found = sfx_tracks(getattr(s, "sfx_path", s.music_path.parent / "sfx"), wanted_stems)
    ai_prov = _active_ai_music_provider(s)
    return {
        "music_categories": sorted(music_by_cat),
        "music_counts": music_by_cat,
        "sfx_stems": sorted(stems_found),
        "ai_music_provider": ai_prov,
        "has_real_music": bool(music_by_cat) or bool(ai_prov),
        "has_real_sfx": bool(stems_found),
        "music_fade_out_minutes": int(getattr(s, "music_fade_out_minutes", 0) or 0),
        "sleep_dim_minutes": int(getattr(s, "sleep_dim_minutes", 0) or 0),
        "black_screen_after": int(getattr(s, "black_screen_after", 0) or 0),
    }


def _active_ai_music_provider(s) -> str | None:
    prov = getattr(s, "music_provider", "library")
    if prov == "elevenlabs" and os.environ.get("ELEVENLABS_API_KEY", "").strip():
        return "elevenlabs"
    if prov == "replicate" and os.environ.get("REPLICATE_API_TOKEN", "").strip():
        return "replicate"
    return None


# ── optional Freesound CC0 stem fetcher & AI music generator ───────────────────

def fetch_sfx_stem(stem: str, sfx_dir: Path, session=None) -> Path | None:
    """Download one clean CC0 field-recording stem from Freesound when FREESOUND_API_KEY is set."""
    key = os.environ.get("FREESOUND_API_KEY", "").strip()
    if not key or stem not in _FREESOUND_QUERIES:
        return None
    dest_dir = sfx_dir / stem
    dest_dir.mkdir(parents=True, exist_ok=True)
    existing = [p for p in dest_dir.iterdir() if p.suffix.lower() in AUDIO_EXTS]
    if existing:
        return existing[0]
    import requests
    http = session or requests
    try:
        r = http.get(
            "https://freesound.org/apiv2/search/text/",
            timeout=20,
            params={
                "query": _FREESOUND_QUERIES[stem],
                "filter": 'license:"Creative Commons 0" duration:[25 TO 360]',
                "sort": "rating_desc",
                "fields": "id,name,duration,previews",
                "page_size": 5,
                "token": key,
            },
        )
        if not r.ok:
            return None
        for hit in r.json().get("results") or []:
            url = (hit.get("previews") or {}).get("preview-hq-mp3")
            if not url:
                continue
            out = dest_dir / f"freesound_{hit['id']}_{stem}.mp3"
            resp = http.get(url, timeout=60)
            if resp.ok and len(resp.content) > 50_000:
                out.write_bytes(resp.content)
                logger.info(f"Fetched CC0 SFX stem '{stem}' from Freesound (#{hit['id']})")
                return out
    except Exception as exc:
        logger.debug(f"Freesound fetch for '{stem}' skipped: {exc}")
    return None


def generate_ai_music_tracks(theme: dict, work: Path, s, count: int = 3) -> list[Path]:
    """
    Optionally generate original instrumental tracks via ElevenLabs or Replicate.
    Cached in work/ai_music/ so resume runs never pay twice.
    """
    prov = _active_ai_music_provider(s)
    if not prov:
        return []
    out_dir = work / "ai_music"
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(p for p in out_dir.iterdir() if p.suffix.lower() in AUDIO_EXTS)
    if len(existing) >= count:
        return existing[:count]

    import requests
    cats = ", ".join(theme.get("music_categories") or ["warm ambient pads"])
    prompt = (
        f"Ultra-calm, slow, seamless instrumental {cats} for {theme.get('label', 'deep sleep')}, "
        f"no drums, no percussion, no vocals, gentle reverb, peaceful harmonic swells"
    )
    paths: list[Path] = list(existing)
    for idx in range(len(existing), count):
        dest = out_dir / f"ai_track_{idx:02d}.mp3"
        try:
            if prov == "elevenlabs":
                r = requests.post(
                    "https://api.elevenlabs.io/v1/sound-generation",
                    headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"].strip(),
                             "Content-Type": "application/json"},
                    json={"text": f"{prompt}, variation {idx + 1}", "duration_seconds": 22.0,
                          "prompt_influence": 0.45},
                    timeout=90,
                )
                r.raise_for_status()
                dest.write_bytes(r.content)
                paths.append(dest)
            elif prov == "replicate":
                r = requests.post(
                    "https://api.replicate.com/v1/predictions",
                    headers={"Authorization": f"Bearer {os.environ['REPLICATE_API_TOKEN'].strip()}",
                             "Content-Type": "application/json", "Prefer": "wait=60"},
                    json={
                        "version": "671ac645ce5e552cc63a54a2bbff63fcf798043055d2dac5fc9e36a837eedcfb",
                        "input": {"prompt": f"{prompt}, part {idx + 1}", "duration": 30,
                                  "model_version": "stereo-large", "output_format": "mp3"},
                    },
                    timeout=120,
                )
                r.raise_for_status()
                audio_url = r.json().get("output")
                if isinstance(audio_url, str) and audio_url.startswith("http"):
                    dl = requests.get(audio_url, timeout=60)
                    dl.raise_for_status()
                    dest.write_bytes(dl.content)
                    paths.append(dest)
        except Exception as exc:
            logger.warning(f"AI music generation ({prov}) track {idx} failed: {exc}")
            break
    return paths


# ── upgraded procedural ambient (warm pink/brown noise + soft harmonic pads) ───

def _periodic(freq_hz: float, loop_s: float) -> float:
    """Nearest frequency with a whole number of cycles in the loop (seamless repeat)."""
    cycles = max(1, round(freq_hz * loop_s))
    return cycles / loop_s


def _colored_noise(n: int, beta: float, rng: np.random.Generator,
                   low_hz: float = 40.0, high_hz: float = 8000.0) -> np.ndarray:
    """FFT-shaped 1/f^beta noise (beta=1 pink, beta=2 brown) with clean band limits (zero hiss)."""
    white = rng.standard_normal(n).astype(np.float32)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / SR)
    freqs[0] = 1.0
    shape = (freqs ** (-beta / 2.0)).astype(np.float32)
    # Smooth band-pass roll-off to avoid rumble below low_hz and harsh sibilance above high_hz
    hp = 1.0 / np.sqrt(1.0 + (low_hz / np.maximum(freqs, 1.0)) ** 4)
    lp = 1.0 / np.sqrt(1.0 + (freqs / max(high_hz, 200.0)) ** 4)
    shaped = np.fft.irfft(spec * shape * hp * lp, n=n).astype(np.float32)
    peak = float(np.abs(shaped).max()) or 1.0
    return shaped / peak


def _noise_texture(kind: str, n: int, rng: np.random.Generator, loop_s: float) -> np.ndarray:
    t = np.arange(n, dtype=np.float32) / SR
    if kind == "ocean":
        brown = _colored_noise(n, beta=1.9, rng=rng, low_hz=45.0, high_hz=2600.0)
        foam = _colored_noise(n, beta=1.1, rng=rng, low_hz=400.0, high_hz=5500.0)
        swell = 0.45 + 0.55 * (np.sin(2 * np.pi * _periodic(1 / 9.5, loop_s) * t) ** 2)
        foam_env = np.clip(np.sin(2 * np.pi * _periodic(1 / 9.5, loop_s) * t - 0.6), 0, 1) ** 2
        return (0.78 * brown * swell + 0.28 * foam * foam_env).astype(np.float32)
    if kind == "wind":
        brown = _colored_noise(n, beta=1.8, rng=rng, low_hz=60.0, high_hz=1800.0)
        gust = 0.55 + 0.45 * np.sin(2 * np.pi * _periodic(1 / 21.0, loop_s) * t)
        return (brown * gust).astype(np.float32)
    if kind == "rain":
        # Warm pink-brown rain bed (no harsh white-noise hiss) + subtle varied window droplets
        bed = _colored_noise(n, beta=1.25, rng=rng, low_hz=90.0, high_hz=6500.0)
        rumble = _colored_noise(n, beta=2.0, rng=rng, low_hz=45.0, high_hz=500.0)
        drops = np.zeros(n, dtype=np.float32)
        count = max(1, int(loop_s * 5))
        for pos in rng.integers(0, max(1, n - 1200), size=count):
            ln = int(rng.integers(240, 720))
            tt = np.arange(ln, dtype=np.float32) / SR
            f_drop = rng.uniform(900.0, 2600.0)
            drop = np.sin(2 * np.pi * f_drop * tt) * np.exp(-tt * rng.uniform(35.0, 75.0))
            drops[pos:pos + ln] += drop * rng.uniform(0.06, 0.18)
        return (0.72 * bed + 0.25 * rumble + 0.35 * drops).astype(np.float32)
    # stream / waterfall: warm pink noise with gentle babbling modulation
    pink = _colored_noise(n, beta=1.15, rng=rng, low_hz=120.0, high_hz=5800.0)
    ripple = 0.78 + 0.22 * np.sin(2 * np.pi * _periodic(1 / 4.8, loop_s) * t)
    return (pink * ripple).astype(np.float32)


def _bowl(f0: float, length_s: float, rng: np.random.Generator) -> np.ndarray:
    """One singing-bowl strike: inharmonic partials with slow beating and long decay."""
    n = int(length_s * SR)
    t = np.arange(n, dtype=np.float32) / SR
    out = np.zeros(n, dtype=np.float32)
    for ratio, amp, tau in ((1.0, 1.0, 9.0), (2.76, 0.45, 6.0), (5.40, 0.2, 4.0), (8.93, 0.08, 2.5)):
        f = f0 * ratio
        beat = 1 + 0.28 * np.sin(2 * np.pi * rng.uniform(0.3, 1.1) * t)
        out += (amp * np.sin(2 * np.pi * f * t) * beat * np.exp(-t / tau)).astype(np.float32)
    attack = np.minimum(1.0, t / 0.025)
    return (out * attack / 1.9).astype(np.float32)


def generate_ambient_loop(theme: dict, dest: Path, loop_s: float = 300.0, seed: int = 0,
                          binaural: bool = True, drone_level: float = 1.0) -> Path:
    """Write a seamless warm stereo ambient loop (16-bit WAV) for *theme*."""
    rng = np.random.default_rng(seed)
    xfade = min(8.0, loop_s / 4)
    total = loop_s + xfade
    n = int(total * SR)
    t = np.arange(n, dtype=np.float32) / SR
    left = np.zeros(n, dtype=np.float32)
    right = np.zeros(n, dtype=np.float32)

    # Warm lush drone chord (gentle fundamental + octave warmth, slow organic breathing)
    if drone_level > 0:
        base = float(theme["base_hz"])
        for i, st in enumerate(theme["chord"]):
            f = base * 2 ** (st / 12)
            amp = (0.18 / (1 + 0.40 * i)) * drone_level
            swell = 0.55 + 0.45 * np.sin(2 * np.pi * _periodic(1 / (44 + 19 * i), loop_s) * t + i)
            detune = 1.0018 + 0.0006 * i
            # Soft warm harmonic blend (fundamental + subtle detuned chorus + gentle 2nd harmonic)
            voice = (
                np.sin(2 * np.pi * f * t)
                + 0.45 * np.sin(2 * np.pi * f * detune * t + 0.7)
                + 0.12 * np.sin(2 * np.pi * (f * 2.0) * t + 1.4)
            ) * amp * swell
            pan = 0.5 + 0.28 * np.sin(2 * np.pi * _periodic(1 / (63 + 11 * i), loop_s) * t)
            left += (voice * (1 - pan)).astype(np.float32)
            right += (voice * pan).astype(np.float32)

        # Subtle binaural beat: carrier in left ear, carrier + beat in right.
        if binaural and theme.get("beat_hz"):
            carrier = base * 2 if base * 2 < 360 else base
            left += (0.045 * drone_level * np.sin(2 * np.pi * carrier * t)).astype(np.float32)
            right += (0.045 * drone_level * np.sin(2 * np.pi * (carrier + float(theme["beat_hz"])) * t)).astype(np.float32)

    # Warm FFT-shaped nature textures
    for kind, level in (theme.get("textures") or {}).items():
        tex = _noise_texture(kind, n, rng, loop_s) * float(level) * 0.40
        shift = int(SR * 0.017)
        left += tex
        right += np.roll(tex, shift)

    # Singing bowls (wrap seamlessly across the loop boundary)
    per_min = float(theme.get("bowls") or 0)
    if per_min > 0 and drone_level > 0:
        base = float(theme["base_hz"])
        strikes = max(1, int(per_min * loop_s / 60))
        bowl_f0 = base * (2 if base < 180 else 1)
        for _ in range(strikes):
            start = int(rng.uniform(0, loop_s) * SR)
            hit = _bowl(bowl_f0 * rng.choice([1.0, 1.5, 2.0]), 18.0, rng) * rng.uniform(0.22, 0.40)
            idx = (start + np.arange(len(hit))) % int(loop_s * SR)
            pan = rng.uniform(0.3, 0.7)
            np.add.at(left, idx, hit * (1 - pan))
            np.add.at(right, idx, hit * pan)

    # Equal-power seamless loop crossfade
    m, L = int(xfade * SR), int(loop_s * SR)
    fade = np.linspace(0, np.pi / 2, m, dtype=np.float32)
    for ch in (left, right):
        ch[:m] = ch[:m] * np.sin(fade) + ch[L:L + m] * np.cos(fade)
    stereo = np.stack([left[:L], right[:L]], axis=1)
    peak = float(np.abs(stereo).max()) or 1.0
    stereo = (stereo / peak * 0.85 * 32767).astype(np.int16)

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.stem + ".part.wav")
    with wave.open(str(part), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(stereo.tobytes())
    part.replace(dest)
    return dest


# ── library + 3-bus final mix ──────────────────────────────────────────────────

def _probe_duration(path: Path) -> float:
    from config import FFPROBE_EXE
    out = subprocess.run([FFPROBE_EXE, "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True)
    try:
        return float(json.loads(out.stdout)["format"]["duration"])
    except Exception:
        return 0.0


def _playlist(tracks: list[Path], duration_s: float, seed: str, xfade: float) -> list[tuple[Path, float]]:
    """Shuffled tracks repeated until they cover *duration_s* (accounting for crossfades)."""
    rng = random.Random(seed)
    known = [(t, _probe_duration(t)) for t in tracks]
    known = [(t, d) for t, d in known if d > xfade * 2 + 5]
    if not known:
        return []
    out, covered = [], 0.0
    while covered < duration_s + xfade:
        batch = known[:]
        rng.shuffle(batch)
        for t, d in batch:
            out.append((t, d))
            covered += d - xfade
            if covered >= duration_s + xfade:
                break
        if len(out) > 400:
            break
    return out


def _prepare_sfx_stem_loop(src: Path, dest: Path, xfade: float = 4.0) -> Path:
    """Turn any real field recording into a click-free, warm-filtered seamless loop."""
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    from assemble import _ffmpeg
    dur = _probe_duration(src)
    xf = min(xfade, max(0.5, dur / 4.0))
    if dur > xf * 2 + 2:
        flt = (
            f"[0:a]aresample={SR},aformat=channel_layouts=stereo,highpass=f=35,lowpass=f=11500,asplit[a][b];"
            f"[a]atrim=start={xf:.3f},asetpts=PTS-STARTPTS[A];"
            f"[b]atrim=0:{xf:.3f},asetpts=PTS-STARTPTS[B];"
            f"[A][B]acrossfade=d={xf:.3f}:c1=tri:c2=tri[out]"
        )
        _ffmpeg("-i", str(src), "-filter_complex", flt, "-map", "[out]",
                "-c:a", "pcm_s16le", "-ar", str(SR), str(dest))
    else:
        _ffmpeg("-i", str(src), "-af", f"aresample={SR},aformat=channel_layouts=stereo,highpass=f=35,lowpass=f=11500",
                "-c:a", "pcm_s16le", "-ar", str(SR), str(dest))
    return dest


def build_soundtrack(theme: dict, duration_s: float, work: Path, s, slug: str) -> MusicResult:
    """
    Build the final AAC soundtrack of exactly *duration_s* seconds using the 3-bus mixer:
      Bus 1: Real categorized music tracks (library or optional AI music) + optional fade-out arc
      Bus 2: Real field-recording SFX stems (from sfx/<stem>/ or auto-fetched CC0)
      Bus 3: Warm procedural ambient/binaural pad (muted if pure nature ambience with real SFX)
    """
    from assemble import _ffmpeg
    work.mkdir(parents=True, exist_ok=True)
    out = work / "soundtrack.m4a"
    seed = int.from_bytes(slug.encode()[:8].ljust(8, b"\0"), "little") % (2 ** 32)
    rng = random.Random(slug)

    # 1. Resolve real SFX stems for this theme
    sfx_dir = getattr(s, "sfx_path", s.music_path.parent / "sfx")
    wanted_stems = list(theme.get("sfx_stems") or [])
    for st in wanted_stems:
        if not sfx_tracks(sfx_dir, [st]):
            fetch_sfx_stem(st, sfx_dir)
    found_stems = sfx_tracks(sfx_dir, wanted_stems)
    chosen_stems: list[tuple[str, Path]] = []
    for st_name, files in list(found_stems.items())[:3]:
        src = rng.choice(files)
        loop_wav = work / f"sfx_{st_name}_loop.wav"
        try:
            _prepare_sfx_stem_loop(src, loop_wav)
            chosen_stems.append((st_name, loop_wav))
        except Exception as exc:
            logger.warning(f"SFX stem '{st_name}' prep failed: {exc}")

    # 2. Resolve real music tracks (categorized library or optional AI music)
    cats = theme.get("music_categories")
    tracks: list[Path] = []
    provider = "ambient"
    if getattr(s, "use_library", True):
        tracks = library_tracks(s.music_path, categories=cats)
        if tracks:
            provider = "library"
    if not tracks and (cats is None or len(cats) > 0):
        ai_tracks = generate_ai_music_tracks(theme, work, s, count=3)
        if ai_tracks:
            tracks = ai_tracks
            provider = _active_ai_music_provider(s) or "ai_music"

    xfade = 6.0
    fade_out_min = int(getattr(s, "music_fade_out_minutes", 0) or 0)
    music_dur = duration_s
    if fade_out_min > 0 and fade_out_min * 60.0 < duration_s - 60.0:
        music_dur = fade_out_min * 60.0
    else:
        fade_out_min = 0
    playlist = _playlist(tracks, music_dur, slug, xfade) if tracks else []

    # 3. Determine whether Bus 3 (procedural ambient/binaural pad) should run
    pure_ambience = (cats == [])
    skip_drone = bool(
        chosen_stems and pure_ambience and getattr(s, "pure_ambience_no_drone", True)
    )
    need_ambient = (not playlist and not chosen_stems) or (
        getattr(s, "ambient_with_library", True) and not skip_drone
    )
    loop = work / "ambient_loop.wav"
    if need_ambient and not loop.exists():
        # If real SFX stems exist, don't layer synthetic noise over them (keep only warm pad/binaural)
        amb_theme = dict(theme)
        if chosen_stems:
            amb_theme["textures"] = {}
        drone_lvl = 0.0 if (pure_ambience and not playlist and not chosen_stems and theme.get("textures")) else 1.0
        generate_ambient_loop(amb_theme, loop, loop_s=min(300.0, max(30.0, duration_s)),
                              seed=seed, binaural=s.binaural, drone_level=drone_lvl)

    # 4. Assemble FFmpeg 3-bus filter graph
    fade_in, fade_out = min(10.0, duration_s / 10), min(15.0, duration_s / 8)
    tail = (f"afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={duration_s - fade_out:.2f}:d={fade_out:.2f},"
            f"loudnorm=I={s.loudness_lufs}:TP=-2:LRA=11")

    # Fast single-input path when only procedural ambient is active
    if not playlist and not chosen_stems:
        _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-t", f"{duration_s:.3f}", "-af", tail,
                "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), str(out))
        logger.info("Meditation music: generated ambient soundtrack")
        return MusicResult(out, duration_s, library_tracks=[], ambient=True, provider="ambient")

    args: list[str] = []
    chain: list[str] = []
    mix_inputs: list[str] = []
    idx = 0

    # Bus 1: Music playlist
    if playlist:
        start_i = idx
        for t_path, _ in playlist:
            args += ["-i", str(t_path)]
            idx += 1
        n = len(playlist)
        prev = f"[{start_i}:a]"
        for i in range(1, n):
            label = f"[x{i}]"
            chain.append(f"{prev}[{start_i + i}:a]acrossfade=d={xfade}:c1=tri:c2=tri{label}")
            prev = label
        lib_filters = [f"aresample={SR}", "aformat=channel_layouts=stereo", f"atrim=0:{music_dur:.3f}"]
        if fade_out_min > 0:
            mfade = min(300.0, max(15.0, music_dur * 0.15))
            lib_filters.append(f"afade=t=out:st={max(0.0, music_dur - mfade):.2f}:d={mfade:.2f}")
            lib_filters.append(f"apad=whole_dur={duration_s:.3f}")
        chain.append(f"{prev}{','.join(lib_filters)}[bus_music]")
        mix_inputs.append("[bus_music]")

    # Bus 2: Real field-recording SFX stems
    sfx_db = float(getattr(s, "sfx_bed_db", -6.0)) if playlist else 0.0
    for j, (st_name, st_path) in enumerate(chosen_stems):
        args += ["-stream_loop", "-1", "-i", str(st_path)]
        # Thunder sits slightly softer than main rain bed
        vol_db = sfx_db - (4.0 if "thunder" in st_name else 0.0)
        chain.append(f"[{idx}:a]atrim=0:{duration_s:.3f},volume={vol_db:.1f}dB[bus_sfx_{j}]")
        mix_inputs.append(f"[bus_sfx_{j}]")
        idx += 1

    # Bus 3: Subtle warm ambient / binaural pad
    if need_ambient:
        args += ["-stream_loop", "-1", "-i", str(loop)]
        bed_db = float(getattr(s, "ambient_bed_db", -14.0)) if (playlist or chosen_stems) else 0.0
        chain.append(f"[{idx}:a]atrim=0:{duration_s:.3f},volume={bed_db:.1f}dB[bus_amb]")
        mix_inputs.append("[bus_amb]")
        idx += 1

    if len(mix_inputs) == 1:
        chain.append(f"{mix_inputs[0]}{tail}[out]")
    else:
        chain.append(f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:normalize=0:duration=first,{tail}[out]")

    _ffmpeg(*args, "-filter_complex", ";".join(chain), "-map", "[out]",
            "-t", f"{duration_s:.3f}", "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), str(out))

    names = sorted({t.name for t, _ in playlist})
    stem_names = [st for st, _ in chosen_stems]
    cats_used = sorted({t.parent.name for t, _ in playlist if t.parent.name in MUSIC_CATEGORIES})
    logger.info(
        f"Meditation audio: provider={provider}, music_tracks={len(names)}, "
        f"sfx_stems={stem_names}, ambient_bed={need_ambient}, fade_out_min={fade_out_min}"
    )
    return MusicResult(
        out, duration_s,
        library_tracks=names,
        ambient=need_ambient,
        sfx_stems=stem_names,
        music_categories_used=cats_used,
        provider=provider if playlist else ("sfx" if stem_names else "ambient"),
        music_fade_out_minutes=fade_out_min,
    )
