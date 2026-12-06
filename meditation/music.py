"""
Competitor-grade audio engine for meditation, sleep, rain ambience, and scenic videos.

3-Bus Architecture:
  Bus 1 – Music (categorized library music/<category>/, optional AI music via
          ElevenLabs or Replicate, or backwards-compatible root music/* files)
  Bus 2 – Real Field-Recording SFX Stems (sfx/<stem>/: rain_window, heavy_rain,
          distant_thunder, fireplace_crackle, ocean_waves, forest_stream,
          night_wind, birds_forest) — optionally auto-fetched from Freesound CC0
  Bus 3 – Studio ambient engine (see "studio ambient engine" below): a slow chord progression on
          warm pads, sparse felt-piano / handpan / bell notes that follow the chords, singing bowls,
          realistic rain / ocean / wind / stream / fire / thunder layers, a hall reverb and an
          optional binaural beat; its nature layers step aside when real SFX stems exist

Supports true sleep progression: when `music_fade_out_minutes > 0`, Bus 1 gently
fades out over 5 minutes while Bus 2 (rain/ocean/fireplace) continues for the
rest of the night. Final mix is loudness-normalised (-20 LUFS) and encoded as AAC.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import struct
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
    ai_music: dict = field(default_factory=dict)    # brief + generated / reused / rejected tracks + cost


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
        # what the built-in studio engine plays when the real files are missing
        "built_in_instruments": built_in_instruments(theme or {}) if not (music_by_cat or ai_prov) else [],
        "nature_layers": [LAYER_NAMES[k] for k in nature_layers(theme or {})] if not stems_found else [],
        "music_fade_out_minutes": int(getattr(s, "music_fade_out_minutes", 0) or 0),
        "sleep_dim_minutes": int(getattr(s, "sleep_dim_minutes", 0) or 0),
        "black_screen_after": int(getattr(s, "black_screen_after", 0) or 0),
    }


def _active_ai_music_provider(s) -> str | None:
    prov = getattr(s, "music_provider", "library")
    # "library" = your own music/ files first, then fresh AI music when an ElevenLabs key is set
    if (prov in ("library", "elevenlabs") and getattr(s, "ai_music", True)
            and os.environ.get("ELEVENLABS_API_KEY", "").strip()):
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


# ── studio ambient engine ───────────────────────────────────────────────────────
#
# Everything is rendered as one perfectly periodic loop, so it repeats without a seam:
#   - noise is built in the frequency domain over exactly one loop (periodic by construction)
#   - slow modulations and carriers use whole numbers of cycles per loop (_periodic)
#   - a note that starts near the end simply continues at the start
#   - the reverb tail wraps around (circular convolution)

TABLE = 8192                  # samples per period of a tone's wavetable
PARTIAL_CEILING_HZ = 9000.0   # no partial above this is synthesised
MUSIC_RMS = 0.11              # loudness of the music bus before the final normalisation
NATURE_RMS = 0.26             # loudness of a nature layer at level 1 when it is the whole soundtrack
NATURE_WITH_MUSIC = 0.6       # the same layer as a bed under music
TAU = 2.0 * np.pi

# What the nature stems sound like when no real field recording is loaded: stem -> (layer, level).
_STEM_LAYER = {
    "rain_window": ("rain", 0.55), "heavy_rain": ("rain", 1.0), "distant_thunder": ("thunder", 0.6),
    "fireplace_crackle": ("fire", 0.85), "ocean_waves": ("ocean", 0.8), "forest_stream": ("stream", 0.8),
    "night_wind": ("wind", 0.22), "birds_forest": (None, 0.0),
}

# Scale steps whose chord has a major third; every other step of the scale carries a minor third.
_MAJOR_THIRD = {"major": {0, 5, 7}, "minor": {3, 8, 10}}
_PROGRESSIONS = {
    "minor": ([0, 8, 3, 10, 0, 5, 8, 10], [0, 3, 8, 5, 0, 10, 3, 8], [0, 10, 3, 8, 0, 5, 10, 8]),
    "major": ([0, 9, 5, 7, 0, 4, 5, 9], [0, 5, 9, 7, 0, 4, 7, 5], [0, 9, 4, 5, 0, 7, 5, 9]),
    # no thirds at all: stacks of fifths (sus themes)
    "open": ([0, 7, 3, 10, 0, 5, 7, 10], [0, 3, 7, 5, 0, 10, 3, 7]),
}


def _periodic(freq_hz: float, loop_s: float) -> float:
    """Nearest frequency with a whole number of cycles in the loop (seamless repeat)."""
    cycles = max(1, round(freq_hz * loop_s))
    return cycles / loop_s


def _ramp(n: int) -> np.ndarray:
    """Raised cosine 0 -> 1 over *n* samples."""
    return (0.5 - 0.5 * np.cos(np.pi * np.arange(n, dtype=np.float32) / n)).astype(np.float32)


def _band_noise(n: int, lo: float, hi: float, beta: float, rng: np.random.Generator) -> np.ndarray:
    """Periodic 1/f^beta noise between *lo* and *hi* Hz with RMS 1 (one loop long, so it repeats)."""
    spec = np.fft.rfft(rng.standard_normal(n).astype(np.float32))
    f = np.fft.rfftfreq(n, d=1.0 / SR)
    safe = np.maximum(f, 1e-3)
    shape = np.where(f > 0, safe ** (-beta / 2.0), 0.0)
    hp = 1.0 / np.sqrt(1.0 + (lo / safe) ** 4)
    lp = 1.0 / np.sqrt(1.0 + (f / hi) ** 4)
    out = np.fft.irfft(spec * shape * hp * lp, n=n).astype(np.float32)
    return out / (float(np.sqrt(np.mean(out.astype(np.float64) ** 2))) or 1.0)


def _slow_noise(n: int, cutoff_hz: float, rng: np.random.Generator, loop_s: float) -> np.ndarray:
    """Smooth random wobble (zero mean, spread 1) with no detail faster than *cutoff_hz*; repeats."""
    knots = max(6, int(loop_s * cutoff_hz * 2.0))
    pos = np.arange(knots + 1) * n / knots
    val = np.append(rng.standard_normal(knots), 0.0)
    val[-1] = val[0]                                          # closes the circle
    out = np.interp(np.arange(n, dtype=np.float64), pos, val).astype(np.float32)
    std = float(out.std()) or 1.0
    return np.clip(out / std, -2.6, 2.6)


def _osc(table: np.ndarray, f: float, n: int, phase0: float = 0.0,
         drift: np.ndarray | None = None) -> np.ndarray:
    """*n* samples of wavetable *table* played at *f* Hz; *drift* bends the pitch sample by sample."""
    step = f / SR * TABLE
    if drift is None:
        ph = phase0 * TABLE + step * np.arange(n, dtype=np.float64)
    else:
        ph = phase0 * TABLE + np.cumsum(step * drift, dtype=np.float64)
    ph %= TABLE
    i0 = ph.astype(np.int32)
    frac = (ph - i0).astype(np.float32)
    i1 = i0 + 1
    i1[i1 == TABLE] = 0
    return table[i0] + frac * (table[i1] - table[i0])


def _harmonic_table(partials: int, tilt: float, roll: float, rng: np.random.Generator) -> np.ndarray:
    """One period of a tone whose harmonics fall off like 1/k^tilt and are muted further by exp(-k/roll)."""
    k = np.arange(1, partials + 1, dtype=np.float64)
    amps = k ** -tilt * np.exp(-k / roll)
    t = np.arange(TABLE, dtype=np.float64) / TABLE
    out = np.zeros(TABLE, dtype=np.float64)
    for a, harmonic in zip(amps, k):
        out += a * np.sin(TAU * harmonic * t + rng.uniform(0.0, TAU))
    return (out / (float(np.abs(out).max()) or 1.0)).astype(np.float32)


def _fit_partials(f: float, wanted: int) -> int:
    return max(1, min(wanted, int(PARTIAL_CEILING_HZ / f)))


def _scatter(left: np.ndarray, right: np.ndarray, start: int, mono: np.ndarray, pan: float = 0.5) -> None:
    """Add a mono sound at sample *start*; it wraps around the end of the loop as often as needed.
    pan 0 = left, 1 = right."""
    n, k = len(left), len(mono)
    gl, gr = float(np.cos(pan * np.pi / 2)), float(np.sin(pan * np.pi / 2))
    pos, offset = start % n, 0
    while offset < k:
        head = min(n - pos, k - offset)
        left[pos:pos + head] += mono[offset:offset + head] * gl
        right[pos:pos + head] += mono[offset:offset + head] * gr
        offset += head
        pos = 0


# ── harmony ──

def _harmony(theme: dict, loop_s: float, rng: np.random.Generator) -> dict:
    """Key, chords (with their notes) and melody scale of one loop."""
    base = float(theme.get("base_hz") or 110.0)
    chord = [int(x) for x in theme.get("chord") or [0, 7, 12]]
    if any(x % 12 in (3, 4) for x in chord):
        mode = "major" if any(x % 12 == 4 for x in chord) else "minor"
    else:
        mode = "open"
    count = max(2, round(loop_s / 40.0))
    prog = list(_PROGRESSIONS[mode][int(rng.integers(len(_PROGRESSIONS[mode])))])
    while len(prog) < count:
        prog += prog
    step_s = loop_s / count
    octave = 2.0 if base < 150.0 else 1.0
    chords = []
    for i in range(count):
        step = prog[i]
        if mode == "open":
            tones = [0, 7, 12, 17] if step else [0, 5, 7, 12]
        else:
            tones = [0, 7, 12, 12 + (4 if step in _MAJOR_THIRD[mode] else 3)]
            if i and rng.random() < 0.35:
                tones.append(14)                             # a soft ninth for colour
        root = base * octave * 2 ** (step / 12)
        chords.append({
            "t": i * step_s, "dur": step_s, "step": step,
            "freqs": [root * 2 ** (iv / 12) for iv in tones],
            "pcs": {(step + iv) % 12 for iv in tones},
        })
    scale = [0, 2, 4, 7, 9] if mode == "major" else [0, 3, 5, 7, 10]
    lead_root = base * octave
    return {"base": base, "mode": mode, "chords": chords, "scale": scale, "lead_root": lead_root}


def _chord_at(harm: dict, t: float) -> dict:
    return harm["chords"][min(len(harm["chords"]) - 1, int(t // harm["chords"][0]["dur"]))]


def _lead_notes(harm: dict, instrument: str, loop_s: float, rng: np.random.Generator) -> list[tuple[float, float, float]]:
    """(time, frequency, velocity) of a sparse lead line: short phrases with long rests, following the chords."""
    out: list[tuple[float, float, float]] = []

    def pick(t: float, high: bool = False) -> float:
        chord = _chord_at(harm, t)
        options = [d + oct_ for d in harm["scale"] for oct_ in ((12, 24) if high else (0, 12))]
        consonant = [d for d in options if d % 12 in chord["pcs"]]
        degree = int(rng.choice(consonant)) if consonant and rng.random() < 0.65 else int(rng.choice(options))
        return harm["lead_root"] * 2 ** (degree / 12)

    if instrument == "bell":
        count = max(1, int(loop_s / rng.uniform(13.0, 22.0)))
        for t in sorted(rng.uniform(0.0, loop_s, size=count)):
            out.append((float(t), pick(float(t), high=True), float(rng.uniform(0.4, 0.7))))
        return out
    gap = (2.4, 5.8) if instrument == "piano" else (1.3, 3.4)
    t = float(rng.uniform(0.0, 5.0))
    while t < loop_s:
        for _ in range(int(rng.integers(2, 6))):
            f, vel = pick(t), float(rng.uniform(0.45, 0.9))
            out.append((t, f, vel))
            if instrument == "piano" and rng.random() < 0.2:
                out.append((t, f / 2.0, vel * 0.6))            # a low open octave under the melody note
            t += float(rng.uniform(*gap))
        t += float(rng.uniform(7.0, 16.0))
    return out


# ── instruments ──

def _env(n: int, attack_s: float, release_s: float = 0.0, curve: float = 1.0) -> np.ndarray:
    """Raised-cosine attack and release."""
    a = max(1, min(n, int(attack_s * SR)))
    r = max(0, min(n - a, int(release_s * SR)))
    env = np.ones(n, dtype=np.float32)
    env[:a] = _ramp(a) ** curve
    if r:
        env[n - r:] *= _ramp(r)[::-1]
    return env


def _piano_tables(f: float, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    k = _fit_partials(f, 14)
    bright = _harmonic_table(k, 1.3, 8.0, rng)
    dull = _harmonic_table(max(1, k // 2), 2.4, 12.0, rng)
    return bright, dull


def _piano_note(f: float, vel: float, rng: np.random.Generator) -> np.ndarray:
    """A soft felt-piano note: the tone darkens as it decays and two slightly detuned strings beat slowly."""
    tau = float(np.clip(6.5 * (220.0 / f) ** 0.5, 2.2, 11.0))
    n = int(min(tau * 5.0, 22.0) * SR)
    t = np.arange(n, dtype=np.float32) / SR
    env = (np.exp(-t / tau) + 0.4 * np.exp(-t / (tau * 0.16))).astype(np.float32)
    env *= _env(n, float(rng.uniform(0.009, 0.022)))
    dark = np.clip(t / (tau * 0.8), 0.0, 1.0).astype(np.float32)
    bright, dull = _piano_tables(f, rng)
    tone = _osc(bright, f, n, rng.random()) * (1.0 - dark) + _osc(dull, f, n, rng.random()) * dark
    tone += 0.5 * _osc(bright, f * 1.0011, n, rng.random())
    return tone * env * (vel * 0.34)


def _handpan_note(f: float, vel: float, rng: np.random.Generator) -> np.ndarray:
    tau = float(np.clip(5.0 * (220.0 / f) ** 0.35, 2.5, 8.0))
    n = int(tau * 5.0 * SR)
    t = np.arange(n, dtype=np.float64) / SR
    tone = np.zeros(n, dtype=np.float32)
    for ratio, amp, fast in ((1.0, 1.0, 0.0), (2.0, 0.55, 0.6), (3.0, 0.3, 1.2), (4.12, 0.1, 1.8), (5.43, 0.05, 2.4)):
        if f * ratio < PARTIAL_CEILING_HZ:
            tone += (amp * np.sin(TAU * f * ratio * t + rng.uniform(0.0, TAU)) * np.exp(-t * fast / tau)).astype(np.float32)
    return (tone * _env(n, 0.006) * np.exp(-t / tau) * (vel * 0.34)).astype(np.float32)


def _bell_note(f: float, vel: float, rng: np.random.Generator) -> np.ndarray:
    n = int(4.5 * SR)
    t = np.arange(n, dtype=np.float64) / SR
    tone = np.zeros(n, dtype=np.float32)
    for ratio, amp, tau in ((1.0, 1.0, 1.6), (2.0, 0.12, 0.7), (4.0, 0.38, 0.6), (5.42, 0.06, 0.35)):
        if f * ratio < PARTIAL_CEILING_HZ:
            tone += (amp * np.sin(TAU * f * ratio * t + rng.uniform(0.0, TAU)) * np.exp(-t / tau)).astype(np.float32)
    return (tone * _env(n, 0.003) * (vel * 0.2)).astype(np.float32)


def _bowl(f0: float, length_s: float, rng: np.random.Generator) -> np.ndarray:
    """One singing-bowl strike: inharmonic partials, each a slightly detuned pair that slowly beats."""
    n = int(length_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    out = np.zeros(n, dtype=np.float32)
    for ratio, amp, tau in ((1.0, 1.0, 11.0), (2.71, 0.38, 7.0), (5.15, 0.16, 4.5), (8.6, 0.05, 2.5)):
        for side in (-1.0, 1.0):
            f = f0 * ratio * (1.0 + side * rng.uniform(0.0008, 0.0022))
            if f < PARTIAL_CEILING_HZ:
                out += (amp * 0.6 * np.sin(TAU * f * t + rng.uniform(0.0, TAU)) * np.exp(-t / tau)).astype(np.float32)
    tap = int(0.04 * SR)
    out[:tap] += (0.1 * _band_noise(tap, 120.0, 1600.0, 1.0, rng) * np.exp(-t[:tap] / 0.008)).astype(np.float32)
    out *= np.minimum(1.0, t / 0.03)
    return out / 2.4


def _pad_chord(left: np.ndarray, right: np.ndarray, start: float, chord: dict, rng: np.random.Generator,
               loop_s: float, strings: bool) -> None:
    """One chord on the pads: every note swells in, breathes and fades; left and right are detuned for width."""
    dur = chord["dur"]
    late = 5.0
    n = int((dur + late) * SR)
    t = np.arange(n, dtype=np.float32) / SR
    drift = 1.0 + 0.0012 * np.sin(TAU * _periodic(rng.uniform(0.05, 0.11), loop_s) * t + rng.uniform(0.0, TAU))
    common = _env(n, float(np.clip(dur * 0.35, 5.0, 24.0)), float(np.clip(dur * 0.3, 5.0, 14.0)))
    k = _fit_partials(min(chord["freqs"]), 22 if strings else 16)
    table = _harmonic_table(k, 1.35 if strings else 1.5, 9.0 if strings else 8.0, rng)
    for f in chord["freqs"]:
        amp = 0.2 / (1.0 + 0.25 * np.log2(f / chord["freqs"][0]))
        det = rng.uniform(0.0009, 0.0018) * (1.6 if strings else 1.0)
        breathe = 1.0 + 0.2 * np.sin(TAU * _periodic(rng.uniform(1.0 / 70.0, 1.0 / 28.0), loop_s) * t + rng.uniform(0.0, TAU))
        l_pan, r_pan = (0.2, 0.8) if rng.random() < 0.5 else (0.8, 0.2)
        env = common.copy()
        delay = int(rng.uniform(0.0, late) * SR)
        env = np.concatenate([np.zeros(delay, dtype=np.float32), env[:n - delay]])
        voice = amp * breathe * env
        _scatter(left, right, int(start * SR), voice * _osc(table, f * (1.0 - det), n, rng.random(), drift), l_pan)
        _scatter(left, right, int(start * SR), voice * _osc(table, f * (1.0 + det), n, rng.random(), drift), l_pan)
        _scatter(left, right, int(start * SR), voice * _osc(table, f * (1.0 + 2.0 * det), n, rng.random(), drift) * 0.6, r_pan)
        if strings:
            _scatter(left, right, int(start * SR), voice * _osc(table, f * (1.0 - 2.2 * det), n, rng.random(), drift) * 0.6, r_pan)


def _music(theme: dict, loop_s: float, rng: np.random.Generator, melody: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """The dry music of one loop: pads, a soft bass, a sparse lead and singing bowls (reverb is added later)."""
    n = int(loop_s * SR)
    left = np.zeros(n, dtype=np.float32)
    right = np.zeros(n, dtype=np.float32)
    cats = [str(c) for c in (theme.get("music_categories") or [])]
    harm = _harmony(theme, loop_s, rng)
    strings = "cinematic_orchestral" in cats

    # The bed: a slow chord progression on warm pads with a soft bass root under every chord.
    k = _fit_partials(harm["base"], 7)
    bass_table = _harmonic_table(k, 2.0, 10.0, rng)
    bass_octave = 1.0 if harm["base"] < 150.0 else 0.5
    for chord in harm["chords"]:
        _pad_chord(left, right, chord["t"], chord, rng, loop_s, strings)
        m = int((chord["dur"] + 2.0) * SR)
        bass = _osc(bass_table, harm["base"] * bass_octave * 2 ** (chord["step"] / 12), m, rng.random()) * _env(m, 4.0, 4.0)
        _scatter(left, right, int(chord["t"] * SR), bass * 0.4, 0.5)

    if melody:
        # The lead, chosen by the theme's music folders.
        if "handpan" in cats and cats.index("handpan") == 0:
            lead = "handpan"
        elif "piano" in cats:
            lead = "piano"
        elif "handpan" in cats:
            lead = "handpan"
        elif cats:
            lead = "bell"
        else:
            lead = ""
        for t, f, vel in _lead_notes(harm, lead or "bell", loop_s, rng) if lead else []:
            pan = float(rng.uniform(0.3, 0.7))
            if lead == "piano":
                note = _piano_note(f, vel, rng)
            elif lead == "handpan":
                note = _handpan_note(f, vel, rng)
            else:
                note = _bell_note(f, vel, rng)
            _scatter(left, right, int(t * SR), note, pan)

        per_min = float(theme.get("bowls") or 0.0) or (1.2 if "tibetan_bowls" in cats else 0.0)
        if per_min > 0:
            f0 = harm["base"] * (2.0 if harm["base"] < 180.0 else 1.0)
            for t in sorted(rng.uniform(0.0, loop_s, size=max(1, int(per_min * loop_s / 60.0)))):
                strike = _bowl(f0 * float(rng.choice([1.0, 1.5, 2.0])), 20.0, rng) * float(rng.uniform(0.5, 0.9))
                _scatter(left, right, int(t * SR), strike, float(rng.uniform(0.3, 0.7)))
    return left, right


def _impulse_response(seconds: float, rng: np.random.Generator) -> np.ndarray:
    """A warm hall: decaying noise that gets darker with time, plus a few early reflections."""
    n = int(seconds * SR)
    t = np.arange(n, dtype=np.float32) / SR
    noise = rng.standard_normal(n).astype(np.float32)
    fade = np.clip(t / (seconds * 0.7), 0.0, 1.0).astype(np.float32)
    ir = (10.0 ** (-3.0 * t / seconds)).astype(np.float32) * (
        _lowpass(noise, 6500.0) * (1.0 - fade) + _lowpass(noise, 1500.0) * fade)
    ir *= np.clip(t / 0.02, 0.0, 1.0)
    ir /= float(np.sqrt(np.sum(ir.astype(np.float64) ** 2))) or 1.0
    for delay, gain in ((0.013, 0.06), (0.021, 0.05), (0.034, 0.04), (0.055, 0.03)):
        ir[int(delay * SR)] += gain
    return ir.astype(np.float32)


def _lowpass(x: np.ndarray, hz: float) -> np.ndarray:
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), d=1.0 / SR)
    return np.fft.irfft(spec / np.sqrt(1.0 + (f / hz) ** 4), n=len(x)).astype(np.float32)


def _circular_reverb(left: np.ndarray, right: np.ndarray, rng: np.random.Generator,
                     seconds: float = 5.5) -> tuple[np.ndarray, np.ndarray]:
    """Convolution reverb whose tail wraps around the loop."""
    n = len(left)
    nfft = 1 << int(np.ceil(np.log2(n + seconds * SR)))
    out = []
    for ch in (left, right):
        ir = _impulse_response(seconds, rng)
        full = np.fft.irfft(np.fft.rfft(ch, nfft) * np.fft.rfft(ir, nfft), nfft)
        wet = full[:n].copy()
        wet[:len(ir) - 1] += full[n:n + len(ir) - 1]
        out.append(wet.astype(np.float32))
    return out[0], out[1]


# ── nature ──

def _rain(n: int, loop_s: float, rng: np.random.Generator, heavy: bool) -> tuple[np.ndarray, np.ndarray]:
    hiss = _band_noise(n, 500.0, 9500.0, 0.5, rng)
    body = _band_noise(n, 120.0, 900.0, 1.3, rng)
    weather = 0.85 + 0.2 * _slow_noise(n, 0.25, rng, loop_s)
    left = hiss * weather + 0.55 * body
    right = np.roll(hiss, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * weather + 0.55 * np.roll(body, int(rng.uniform(3.0, loop_s - 3.0) * SR))
    for _ in range(int(loop_s * (42.0 if heavy else 17.0))):
        length = int(0.05 * SR)
        t = np.arange(length, dtype=np.float32) / SR
        f = float(rng.uniform(1500.0, 7000.0))
        drop = (np.sin(TAU * f * t) * np.exp(-t / rng.uniform(0.003, 0.014)) * rng.uniform(0.1, 1.0) ** 2 * 0.9).astype(np.float32)
        _scatter(left, right, int(rng.integers(0, n)), drop, float(rng.uniform(0.1, 0.9)))
    return _norm_stereo(left, right)


def _ocean(n: int, loop_s: float, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    swell = 0.55 * _slow_noise(n, 0.07, rng, loop_s) + 0.3 * _slow_noise(n, 0.2, rng, loop_s)
    env = np.clip(1.0 + swell, 0.15, 2.2)                     # irregular waves, a crest every 8-14 s
    crest = np.clip(env - 0.6, 0.0, None) ** 1.6
    low = _band_noise(n, 30.0, 260.0, 1.9, rng)
    wash = _band_noise(n, 260.0, 1500.0, 1.1, rng)
    foam = _band_noise(n, 1200.0, 7500.0, 0.8, rng)
    left = 0.8 * low * (0.55 + 0.45 * env) + 0.6 * wash * env + 0.45 * foam * crest
    right = (0.8 * np.roll(low, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * (0.55 + 0.45 * env)
             + 0.6 * np.roll(wash, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * env
             + 0.45 * np.roll(foam, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * crest)
    return _norm_stereo(left, right)


def _wind(n: int, loop_s: float, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    gust = np.clip(0.55 + 0.45 * _slow_noise(n, 0.05, rng, loop_s), 0.05, 1.2)
    gust2 = np.clip(0.5 + 0.5 * _slow_noise(n, 0.2, rng, loop_s), 0.0, 1.3)
    low = _band_noise(n, 140.0, 600.0, 1.0, rng)
    mid = _band_noise(n, 500.0, 2000.0, 1.0, rng)
    hiss = _band_noise(n, 2000.0, 6000.0, 0.8, rng)
    left = 0.8 * low * (0.35 + 0.65 * gust) + 0.4 * mid * gust2 + 0.08 * hiss * gust2
    right = (0.8 * np.roll(low, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * (0.35 + 0.65 * gust)
             + 0.4 * np.roll(mid, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * gust2
             + 0.08 * np.roll(hiss, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * gust2)
    return _norm_stereo(left, right)


def _stream(n: int, loop_s: float, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    babble = 0.75 + 0.25 * _slow_noise(n, 2.5, rng, loop_s)
    water = _band_noise(n, 250.0, 8500.0, 0.9, rng)
    low = _band_noise(n, 80.0, 300.0, 1.5, rng)
    left = water * babble + 0.35 * low
    right = np.roll(water, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * babble + 0.35 * np.roll(low, int(rng.uniform(3.0, loop_s - 3.0) * SR))
    for _ in range(int(loop_s * 1.5)):                        # little blips of water
        length = int(0.09 * SR)
        t = np.arange(length, dtype=np.float32) / SR
        f0 = float(rng.uniform(500.0, 1400.0))
        blip = (np.sin(TAU * (f0 * t + 0.5 * 2600.0 * t * t)) * np.exp(-t / rng.uniform(0.012, 0.03)) * rng.uniform(0.1, 0.5)).astype(np.float32)
        _scatter(left, right, int(rng.integers(0, n)), blip, float(rng.uniform(0.1, 0.9)))
    return _norm_stereo(left, right)


def _fire(n: int, loop_s: float, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    low = _band_noise(n, 30.0, 220.0, 2.0, rng) * (0.75 + 0.25 * _slow_noise(n, 0.5, rng, loop_s))
    left = 0.9 * low
    right = 0.9 * np.roll(low, int(rng.uniform(3.0, loop_s - 3.0) * SR))
    for _ in range(int(loop_s * 3.0)):
        length = int(0.045 * SR)
        burst = rng.standard_normal(length + 2).astype(np.float32)
        burst = np.diff(np.diff(burst))                       # brighter than the noise it came from
        pop = (burst * np.exp(-np.arange(length, dtype=np.float32) / (rng.uniform(0.002, 0.012) * SR)) * rng.uniform(0.1, 1.0) ** 3 * 1.4).astype(np.float32)
        _scatter(left, right, int(rng.integers(0, n)), pop, float(rng.uniform(0.05, 0.95)))
    return _norm_stereo(*_tame_peaks(left, right, 3.0, 5.0))


def _thunder(n: int, loop_s: float, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    left = np.zeros(n, dtype=np.float32)
    right = np.zeros(n, dtype=np.float32)
    t = float(rng.uniform(4.0, 30.0))
    while t < loop_s:
        length = float(rng.uniform(5.0, 11.0))
        m = int(length * SR)
        tt = np.arange(m, dtype=np.float32) / SR
        rumble = _band_noise(m, 22.0, 110.0, 2.2, rng) + 0.35 * _band_noise(m, 100.0, 380.0, 1.6, rng)
        rumble *= _env(m, float(rng.uniform(0.6, 2.0))) * np.exp(-tt / (length / 3.0)) * (0.6 + 0.4 * _slow_noise(m, 3.0, rng, length))
        _scatter(left, right, int(t * SR), rumble * 0.8, 0.5)
        t += float(rng.uniform(28.0, 75.0))
    return _norm_stereo(*_tame_peaks(left, right, 3.5, 6.0))


def _norm_stereo(left: np.ndarray, right: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    rms = float(np.sqrt((np.mean(left.astype(np.float64) ** 2) + np.mean(right.astype(np.float64) ** 2)) / 2.0)) or 1.0
    return left / rms, right / rms


_LAYERS = {"rain": _rain, "ocean": _ocean, "wind": _wind, "stream": _stream, "fire": _fire, "thunder": _thunder}


def nature_layers(theme: dict) -> dict[str, float]:
    """{layer: level} of the nature sound a theme gets when no real field recording is loaded."""
    levels: dict[str, float] = {}
    for kind, level in (theme.get("textures") or {}).items():
        if kind in _LAYERS:
            levels[kind] = float(level)
    for stem in theme.get("sfx_stems") or []:
        kind, level = _STEM_LAYER.get(str(stem), (None, 0.0))
        if kind and kind not in levels:
            levels[kind] = level
    return levels


LAYER_NAMES = {"rain": "rain", "ocean": "ocean waves", "wind": "soft wind", "stream": "stream water",
               "fire": "crackling fireplace", "thunder": "distant thunder"}
INSTRUMENT_NAMES = {"piano": "soft felt piano", "ambient_pads": "warm ambient pads", "handpan": "handpan",
                    "cinematic_orchestral": "cinematic strings", "tibetan_bowls": "singing bowls"}


def built_in_instruments(theme: dict) -> list[str]:
    """The instruments the studio engine plays for a theme that has no real music files."""
    return [INSTRUMENT_NAMES[c] for c in (theme.get("music_categories") or []) if c in INSTRUMENT_NAMES]


def _render_loop(theme: dict, loop_s: float, rng: np.random.Generator, binaural: bool, music_level: float,
                 melody: bool) -> tuple[np.ndarray, np.ndarray]:
    """One variation of the loop (two float32 channels, peak <= 0.5)."""
    n = int(loop_s * SR)
    left = np.zeros(n, dtype=np.float32)       # the finished loop
    right = np.zeros(n, dtype=np.float32)
    room_l = np.zeros(n, dtype=np.float32)     # what plays inside the hall (gets the reverb)
    room_r = np.zeros(n, dtype=np.float32)
    layers = nature_layers(theme)

    if music_level > 0:
        music_l, music_r = _music(theme, loop_s, rng, melody=melody)
        rms = float(np.sqrt((np.mean(music_l.astype(np.float64) ** 2) + np.mean(music_r.astype(np.float64) ** 2)) / 2.0)) or 1.0
        gain = MUSIC_RMS * music_level / rms
        room_l += music_l * gain
        room_r += music_r * gain
        if binaural and theme.get("beat_hz"):
            base = float(theme.get("base_hz") or 110.0)
            carrier = base * 2.0 if base * 2.0 < 360.0 else base
            t = np.arange(n, dtype=np.float64) / SR
            left += (0.014 * music_level * np.sin(TAU * _periodic(carrier, loop_s) * t)).astype(np.float32)
            right += (0.014 * music_level * np.sin(TAU * _periodic(carrier + float(theme["beat_hz"]), loop_s) * t)).astype(np.float32)

    if layers:
        solo = music_level <= 0
        share = NATURE_RMS if solo else NATURE_RMS * NATURE_WITH_MUSIC
        loudest, spread = max(layers.values()), float(np.sqrt(sum(w * w for w in layers.values())))
        for kind, weight in layers.items():
            gain = share * loudest * weight / spread       # all layers together reach "share * loudest"
            heavy = kind == "rain" and weight >= 0.9
            layer_l, layer_r = _rain(n, loop_s, rng, heavy) if kind == "rain" else _LAYERS[kind](n, loop_s, rng)
            left += layer_l * gain
            right += layer_r * gain
            if not solo and kind in ("fire", "stream", "thunder"):   # a touch of room: same space as the music
                room_l += layer_l * (gain * 0.35)
                room_r += layer_r * (gain * 0.35)

    if music_level > 0 and not any(kind in layers for kind in ("rain", "stream", "ocean")):
        # A breath of studio air over pads and strings that would otherwise be very dark up high.
        air = _band_noise(n, 3000.0, 12000.0, 0.4, rng) * (0.7 + 0.3 * _slow_noise(n, 0.1, rng, loop_s))
        breath = MUSIC_RMS * music_level * 0.07
        left += air * breath
        right += np.roll(air, int(rng.uniform(3.0, loop_s - 3.0) * SR)) * breath

    if music_level > 0:
        wet_l, wet_r = _circular_reverb(room_l, room_r, rng)
        left += room_l * 0.72 + wet_l * 0.55
        right += room_r * 0.72 + wet_r * 0.55
    else:
        left += room_l
        right += room_r

    peak = float(max(np.abs(left).max(), np.abs(right).max()))
    if peak > 0.5:
        left *= 0.5 / peak
        right *= 0.5 / peak
    return left, right


def _tame_peaks(left: np.ndarray, right: np.ndarray, knee_rms: float, ceiling_rms: float) -> tuple[np.ndarray, np.ndarray]:
    """
    Bend the tallest peaks of one layer with a smooth curve: above *knee_rms* times the layer's own
    level, a peak never gets further than *ceiling_rms* times it. Used for the lone tall events of a
    layer (a fire's pops, a roll of thunder) so they cannot push the whole soundtrack down; steady
    beds such as rain keep their natural dynamics.
    """
    rms = float(np.sqrt((np.mean(left.astype(np.float64) ** 2) + np.mean(right.astype(np.float64) ** 2)) / 2.0))
    if rms <= 0:
        return left, right
    knee, span = knee_rms * rms, (ceiling_rms - knee_rms) * rms
    out = []
    for ch in (left, right):
        mag = np.abs(ch)
        over = mag > knee
        if over.any():
            ch = ch.copy()
            ch[over] = np.sign(ch[over]) * (knee + span * np.tanh((mag[over] - knee) / span))
        out.append(ch)
    return out[0], out[1]


class _PcmWriter:
    """16-bit stereo WAV written as a stream; the first frames can be replaced just before closing."""

    def __init__(self, path: Path):
        self._f = open(path, "wb")
        self._f.write(b"\0" * 44)
        self.frames = 0

    def write(self, stereo: np.ndarray) -> None:
        self._f.write(stereo.astype(np.int16).tobytes())
        self.frames += len(stereo)

    def replace_head(self, stereo: np.ndarray) -> None:
        self._f.seek(44)
        self._f.write(stereo.astype(np.int16).tobytes())
        self._f.seek(0, 2)

    def close(self) -> None:
        data = self.frames * 4
        header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + data, b"WAVE", b"fmt ", 16, 1, 2, SR,
                             SR * 4, 4, 16, b"data", data)
        self._f.seek(0)
        self._f.write(header)
        self._f.close()


def generate_ambient_loop(theme: dict, dest: Path, loop_s: float = 300.0, seed: int = 0,
                          binaural: bool = True, drone_level: float = 1.0, melody: bool = True,
                          variations: int = 1) -> Path:
    """
    Write the soundtrack of *theme* as a seamless stereo loop (16-bit WAV).

    *variations* > 1 renders that many different loops (same key and instruments, other chords and
    melodies) and joins them with long cross-fades into one longer loop, so a long video plays
    minutes of music before anything repeats. *drone_level* 0 leaves the music out (a pure nature
    soundscape); *melody* False keeps only the pad bed (under real library music, for example).
    """
    loop_s = max(4.0, float(loop_s))
    variations = max(1, int(variations))
    blend = int(min(8.0, loop_s / 8) * SR)
    n = int(loop_s * SR)
    fade = _ramp(blend)

    def pack(left: np.ndarray, right: np.ndarray) -> np.ndarray:
        # Every piece is written at the same scale (a loop's peak stays far below full scale), so the
        # joined loops never change level at a junction.
        return (np.clip(np.stack([left, right], axis=1), -0.999, 0.999) * 32767.0).astype(np.int16)

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.stem + ".part.wav")
    writer = _PcmWriter(part)
    head = tail = None
    try:
        for v in range(variations):
            left, right = _render_loop(theme, loop_s, np.random.default_rng([int(seed), v]), binaural,
                                       drone_level, melody)
            if v == 0:
                head = (left[:blend].copy(), right[:blend].copy())
                if variations == 1:
                    writer.write(pack(left, right))
                else:                                    # the head is written last, blended with the final tail
                    writer.write(pack(np.zeros(blend, dtype=np.float32), np.zeros(blend, dtype=np.float32)))
                    writer.write(pack(left[blend:n - blend], right[blend:n - blend]))
            else:
                writer.write(pack(left[:blend] * fade + tail[0] * fade[::-1],
                                  right[:blend] * fade + tail[1] * fade[::-1]))
                writer.write(pack(left[blend:n - blend], right[blend:n - blend]))
            tail = (left[n - blend:].copy(), right[n - blend:].copy())
        if variations > 1:                               # the end of the last loop flows into the first
            writer.replace_head(pack(head[0] * fade + tail[0] * fade[::-1],
                                     head[1] * fade + tail[1] * fade[::-1]))
    finally:
        writer.close()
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


def _linear_loudnorm(path: Path, target_lufs: float) -> str:
    """
    loudnorm options that give a measured file one constant gain, instead of the single-pass
    normaliser that keeps re-adjusting the volume. "" when the file cannot be measured.
    """
    from config import FFMPEG_EXE
    if not path.exists():
        return ""
    try:
        proc = subprocess.run(
            [FFMPEG_EXE, "-hide_banner", "-nostats", "-i", str(path), "-af",
             f"loudnorm=I={target_lufs}:TP=-2:LRA=11:print_format=json", "-f", "null", "-"],
            capture_output=True, text=True, timeout=900)
        block = proc.stderr[proc.stderr.rfind("{"):proc.stderr.rfind("}") + 1]
        m = json.loads(block)
        values = {k: float(m[k]) for k in ("input_i", "input_lra", "input_tp", "input_thresh", "target_offset")}
    except Exception:
        return ""
    if not all(np.isfinite(v) for v in values.values()):
        return ""
    return (f":measured_I={values['input_i']}:measured_LRA={values['input_lra']}:measured_TP={values['input_tp']}"
            f":measured_thresh={values['input_thresh']}:offset={values['target_offset']}:linear=true")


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


def _ai_library_has(s, theme: dict) -> bool:
    """Earlier AI tracks of this niche exist (reusable for free when no new one can be made)."""
    try:
        from meditation import music_ai
        root = music_ai.library_dir(s)
        niche = music_ai.niche_of(theme)
        return any(t.get("niche") == niche and (root / t["file"]).exists()
                   for t in music_ai.load_index(root)["tracks"])
    except Exception:
        return False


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
        have = len(sfx_tracks(sfx_dir, [st]).get(st, []))
        if not have and fetch_sfx_stem(st, sfx_dir):
            have = 1
        try:                                        # real-sounding recordings instead of synthesised noise
            from meditation import music_ai
            music_ai.ensure_sfx_stem(st, sfx_dir, s, slug, have=have)
        except Exception as exc:
            logger.debug(f"AI nature sound '{st}' skipped: {exc}")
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
    ai_report: dict = {}
    if not tracks and (cats is None or len(cats) > 0):
        prov = _active_ai_music_provider(s)
        if prov == "elevenlabs" or (getattr(s, "music_provider", "library") in ("library", "elevenlabs")
                                    and getattr(s, "ai_music", True) and _ai_library_has(s, theme)):
            from meditation import music_ai
            ai_tracks, ai_report = music_ai.tracks_for_video(theme, work, s, slug)
            if ai_report.get("skipped"):
                logger.info(f"AI music: {ai_report['skipped']}")
        else:
            ai_tracks = generate_ai_music_tracks(theme, work, s, count=3)
        if ai_tracks:
            tracks = ai_tracks
            provider = "elevenlabs" if ai_report else (prov or "ai_music")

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
        # If real SFX stems exist, don't layer synthetic nature over them (keep only the warm pad)
        amb_theme = dict(theme)
        if chosen_stems:
            amb_theme["textures"] = {}
            amb_theme["sfx_stems"] = []
        solo = not playlist and not chosen_stems
        drone_lvl = 0.0 if (pure_ambience and solo and theme.get("textures")) else 1.0
        # A long video gets three different loops joined seamlessly: about 15 minutes before the music repeats
        variations = 3 if (duration_s >= 1200.0 and drone_lvl > 0 and solo) else 1
        generate_ambient_loop(amb_theme, loop, loop_s=min(300.0, max(30.0, duration_s)),
                              seed=seed, binaural=s.binaural, drone_level=drone_lvl,
                              melody=solo and drone_lvl > 0, variations=variations)

    # 4. Assemble FFmpeg 3-bus filter graph
    fade_in, fade_out = min(10.0, duration_s / 10), min(15.0, duration_s / 8)
    tail = (f"afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={duration_s - fade_out:.2f}:d={fade_out:.2f},"
            f"loudnorm=I={s.loudness_lufs}:TP=-2:LRA=11")

    # Fast single-input path when only procedural ambient is active: the loop is the whole soundtrack,
    # so it can be measured once and played at one constant gain.
    if not playlist and not chosen_stems:
        _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-t", f"{duration_s:.3f}", "-af",
                tail + _linear_loudnorm(loop, float(s.loudness_lufs)),
                "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), str(out))
        logger.info("Meditation music: generated ambient soundtrack")
        return MusicResult(out, duration_s, library_tracks=[], ambient=True, provider="ambient", ai_music=ai_report)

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
        ai_music=ai_report,
    )
