"""
Music for meditation videos — always copyright-safe.

1. Generated ambient (default, free, 100% original): a seamless loop built
   with numpy from the theme's recipe — a slowly breathing drone chord,
   an optional binaural beat (left/right carrier offset, for headphones),
   noise textures (rain / ocean / wind / stream) and Tibetan-style
   singing-bowl strikes. The loop end is crossfaded into its start, so it
   repeats without a click for any video length.
2. Your library: audio files in music/ (mp3, wav, m4a, ogg, flac) — e.g.
   royalty-free tracks from the YouTube Audio Library or Pixabay. They are
   shuffled, crossfaded and repeated to cover the whole video, with the
   generated ambient kept underneath as a quiet bed (configurable).

The result is loudness-normalised (default -20 LUFS) with a gentle fade in
and fade out, encoded as AAC.
"""
from __future__ import annotations

import json
import logging
import random
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

SR = 44_100
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}


@dataclass
class MusicResult:
    path: Path
    duration_s: float
    library_tracks: list[str] = field(default_factory=list)
    ambient: bool = True


# ── generated ambient ───────────────────────────────────────────────────────────

def _periodic(freq_hz: float, loop_s: float) -> float:
    """Nearest frequency with a whole number of cycles in the loop (seamless repeat)."""
    cycles = max(1, round(freq_hz * loop_s))
    return cycles / loop_s


def _noise_texture(kind: str, n: int, rng: np.random.Generator, loop_s: float) -> np.ndarray:
    t = np.arange(n) / SR
    white = rng.standard_normal(n).astype(np.float32)
    if kind in ("ocean", "wind"):
        brown = np.cumsum(white)
        brown -= np.convolve(brown, np.ones(4410) / 4410, mode="same")   # remove drift (high-pass)
        brown /= (np.abs(brown).max() or 1)
        if kind == "ocean":   # waves swelling roughly every 9 s
            swell = 0.55 + 0.45 * np.sin(2 * np.pi * _periodic(1 / 9.0, loop_s) * t) ** 2
            return (brown * swell).astype(np.float32)
        gust = 0.6 + 0.4 * np.sin(2 * np.pi * _periodic(1 / 23.0, loop_s) * t)
        return (brown * gust).astype(np.float32)
    # rain / stream: smoothed white noise (soft hiss), rain adds sparse droplets
    k = 6 if kind == "rain" else 12
    soft = np.convolve(white, np.ones(k) / k, mode="same")
    soft /= (np.abs(soft).max() or 1)
    if kind == "rain":
        drops = np.zeros(n, dtype=np.float32)
        for pos in rng.integers(0, n - 2000, size=int(loop_s * 6)):
            drops[pos:pos + 600] += np.exp(-np.arange(600) / 90) * rng.uniform(0.2, 0.6)
        return (0.8 * soft + 0.3 * drops).astype(np.float32)
    ripple = 0.75 + 0.25 * np.sin(2 * np.pi * _periodic(1 / 5.0, loop_s) * t)
    return (soft * ripple).astype(np.float32)


def _bowl(f0: float, length_s: float, rng: np.random.Generator) -> np.ndarray:
    """One singing-bowl strike: inharmonic partials with slow beating and long decay."""
    n = int(length_s * SR)
    t = np.arange(n) / SR
    out = np.zeros(n, dtype=np.float32)
    for ratio, amp, tau in ((1.0, 1.0, 9.0), (2.76, 0.5, 6.0), (5.40, 0.25, 4.0), (8.93, 0.12, 2.5)):
        f = f0 * ratio
        beat = 1 + 0.3 * np.sin(2 * np.pi * rng.uniform(0.3, 1.2) * t)
        out += (amp * np.sin(2 * np.pi * f * t) * beat * np.exp(-t / tau)).astype(np.float32)
    attack = np.minimum(1.0, t / 0.02)
    return (out * attack / 1.9).astype(np.float32)


def generate_ambient_loop(theme: dict, dest: Path, loop_s: float = 300.0, seed: int = 0,
                          binaural: bool = True) -> Path:
    """Write a seamless stereo ambient loop (16-bit WAV) for *theme*."""
    rng = np.random.default_rng(seed)
    xfade = min(8.0, loop_s / 4)
    total = loop_s + xfade
    n = int(total * SR)
    t = np.arange(n) / SR
    left = np.zeros(n, dtype=np.float32)
    right = np.zeros(n, dtype=np.float32)

    # Drone chord: each voice breathes on its own slow, loop-periodic swell.
    base = float(theme["base_hz"])
    for i, st in enumerate(theme["chord"]):
        f = base * 2 ** (st / 12)
        amp = 0.22 / (1 + 0.35 * i)
        swell = 0.6 + 0.4 * np.sin(2 * np.pi * _periodic(1 / (40 + 17 * i), loop_s) * t + i)
        detune = 1.0015 + 0.0005 * i
        voice = (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * detune * t)) * amp * swell
        pan = 0.5 + 0.3 * np.sin(2 * np.pi * _periodic(1 / (61 + 9 * i), loop_s) * t)
        left += (voice * (1 - pan)).astype(np.float32)
        right += (voice * pan).astype(np.float32)

    # Binaural beat: carrier in the left ear, carrier + beat in the right.
    if binaural and theme.get("beat_hz"):
        carrier = base * 2 if base * 2 < 400 else base
        left += (0.07 * np.sin(2 * np.pi * carrier * t)).astype(np.float32)
        right += (0.07 * np.sin(2 * np.pi * (carrier + float(theme["beat_hz"])) * t)).astype(np.float32)

    # Textures
    for kind, level in (theme.get("textures") or {}).items():
        tex = _noise_texture(kind, n, rng, loop_s) * float(level) * 0.35
        shift = int(SR * 0.013)            # tiny L/R offset = wider stereo image
        left += tex
        right += np.roll(tex, shift)

    # Singing bowls (strike times wrap around, so tails continue across the loop seam)
    per_min = float(theme.get("bowls") or 0)
    if per_min > 0:
        strikes = max(1, int(per_min * loop_s / 60))
        bowl_f0 = base * (2 if base < 180 else 1)
        for _ in range(strikes):
            start = int(rng.uniform(0, loop_s) * SR)
            hit = _bowl(bowl_f0 * rng.choice([1.0, 1.5, 2.0]), 18.0, rng) * rng.uniform(0.25, 0.45)
            idx = (start + np.arange(len(hit))) % int(loop_s * SR)
            pan = rng.uniform(0.3, 0.7)
            np.add.at(left, idx, hit * (1 - pan))
            np.add.at(right, idx, hit * pan)

    # Seamless loop: crossfade the extra tail into the start (equal power).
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


# ── library + final mix ─────────────────────────────────────────────────────────

def _probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True)
    try:
        return float(json.loads(out.stdout)["format"]["duration"])
    except Exception:
        return 0.0


def library_tracks(music_dir: Path) -> list[Path]:
    if not music_dir.exists():
        return []
    return sorted(p for p in music_dir.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file())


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
        if len(out) > 400:      # pathological (very short tracks) — stop growing
            break
    return out


def build_soundtrack(theme: dict, duration_s: float, work: Path, s, slug: str) -> MusicResult:
    """Final AAC soundtrack of exactly *duration_s* seconds."""
    from assemble import _ffmpeg
    work.mkdir(parents=True, exist_ok=True)
    out = work / "soundtrack.m4a"
    loop = work / "ambient_loop.wav"
    seed = int.from_bytes(slug.encode()[:8].ljust(8, b"\0"), "little") % (2 ** 32)
    if not loop.exists():
        generate_ambient_loop(theme, loop, loop_s=min(300.0, max(30.0, duration_s)), seed=seed,
                              binaural=s.binaural)

    fade_in, fade_out = min(10.0, duration_s / 10), min(15.0, duration_s / 8)
    tail = (f"afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={duration_s - fade_out:.2f}:d={fade_out:.2f},"
            f"loudnorm=I={s.loudness_lufs}:TP=-2:LRA=11")
    tracks = library_tracks(s.music_path) if s.use_library else []
    xfade = 6.0
    playlist = _playlist(tracks, duration_s, slug, xfade) if tracks else []

    if playlist:
        args: list[str] = []
        for t, _ in playlist:
            args += ["-i", str(t)]
        args += ["-stream_loop", "-1", "-i", str(loop)]
        n = len(playlist)
        chain, prev = [], "[0:a]"
        for i in range(1, n):
            label = f"[x{i}]"
            chain.append(f"{prev}[{i}:a]acrossfade=d={xfade}:c1=tri:c2=tri{label}")
            prev = label
        lib = prev if n > 1 else "[0:a]"
        chain.append(f"{lib}aresample={SR},aformat=channel_layouts=stereo,atrim=0:{duration_s:.3f}[lib]")
        if s.ambient_with_library:
            chain.append(f"[{n}:a]atrim=0:{duration_s:.3f},volume={s.ambient_bed_db}dB[bed]")
            chain.append(f"[lib][bed]amix=inputs=2:normalize=0:duration=first,{tail}[out]")
        else:
            chain.append(f"[lib]{tail}[out]")
        _ffmpeg(*args, "-filter_complex", ";".join(chain), "-map", "[out]",
                "-t", f"{duration_s:.3f}", "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), str(out))
        names = sorted({t.name for t, _ in playlist})
        logger.info(f"Meditation music: {len(playlist)} library segment(s) from {len(names)} track(s)"
                    f"{' + ambient bed' if s.ambient_with_library else ''}")
        return MusicResult(out, duration_s, library_tracks=names, ambient=s.ambient_with_library)

    _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-t", f"{duration_s:.3f}", "-af", tail,
            "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), str(out))
    logger.info("Meditation music: generated ambient soundtrack")
    return MusicResult(out, duration_s, library_tracks=[], ambient=True)
