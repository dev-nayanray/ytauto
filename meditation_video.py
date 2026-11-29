"""
Long-form meditation / relaxation video pipeline — no voiceover.

    python meditation_video.py --theme deep_sleep --minutes 90 --dry-run
    python meditation_video.py --theme stress_relief                 # render + upload
    python meditation_video.py --list-themes
    python meditation_video.py --theme focus --minutes 2 --dry-run    # quick preview

What it builds (output/meditation_<theme>_<N>m/):

  music.m4a       full-length soundtrack. Uses YOUR royalty-free tracks from
                  music/meditation/ (or music/meditation/<theme>/) when present,
                  otherwise synthesizes an original ambient score: evolving pad
                  chords, a binaural-beat layer, nature-style noise (rain/ocean/
                  wind) and occasional singing-bowl strikes. The synthesized
                  score is 100% original, so it can never get a Content ID claim.
  segments/       ~30 s visual scenes, slowed down, colour-softened
  loop.mp4        the scenes cross-faded into one ~8-12 min visual cycle
  video.mp4       loop.mp4 repeated (stream copy, no re-encode) under the
                  music for the full duration — a 90-minute render takes
                  minutes instead of hours
  thumbnail.jpg   calm frame + large soft headline (meditation-style, not
                  clickbait styles of the tech pipeline)
  seo.json        title / description / tags / hashtags in the format the top
                  long-form meditation channels use
  credits.txt     attribution for user-supplied music (if any) and Pexels

Visual sources, in priority order:
  1. Your own images/videos in assets/meditation/<theme>/ or assets/meditation/
     (jpg/png get a slow Ken-Burns drift, mp4/mov are slowed and looped)
  2. Pexels stock footage for the theme (needs PEXELS_API_KEY)
  3. Procedural slowly-shifting colour gradients (works fully offline)

COPYRIGHT — only put music in music/meditation/ that you own or that is
licensed for YouTube monetization (YouTube Audio Library, Pixabay Music, your
own productions, purchased licences). A popular song or an unlicensed remix
gets a Content ID claim (all revenue goes to the rights holder) or a strike.
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

from config import BASE_DIR, FFMPEG_EXE, FFPROBE_EXE, PEXELS_API_KEY
from jsonio import atomic_write_text

logger = logging.getLogger("meditation_video")

W, H, FPS = 1920, 1080, 24          # 24 fps: calm footage needs no more, files stay smaller
SR = 44_100
SEGMENT_S = 30.0                     # length of one visual scene
XFADE_S = 4.0                        # cross-fade between scenes
MUSIC_DIR = BASE_DIR / "music" / "meditation"
ASSET_DIR = BASE_DIR / "assets" / "meditation"
_AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}
_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm"}

# ── Themes ─────────────────────────────────────────────────────────────────────
# Each theme drives music synthesis, footage search, colours and SEO wording.
# root_hz / chords: pad harmony. beat_hz: binaural beat (delta 1-4 sleep,
# theta 4-8 deep meditation, alpha 8-12 calm focus). noise: texture layer.
THEMES: dict[str, dict] = {
    "deep_sleep": {
        "headline": "DEEP SLEEP",
        "title_core": "Deep Sleep Music",
        "benefits": ["Fall Asleep Fast", "Insomnia Relief", "Calm Mind"],
        "freq_label": "Delta Waves",
        "root_hz": 108.0, "beat_hz": 2.5, "noise": "rain", "noise_gain": 0.10,
        "chords": [[0, 7, 12, 16], [-3, 4, 9, 12], [-5, 2, 7, 14], [-4, 3, 8, 12]],
        "queries": ["night sky stars", "rain window night", "moon clouds", "calm lake night",
                    "aurora borealis", "candle dark", "milky way timelapse"],
        "colors": ["0x0b1026", "0x1b2a5c", "0x2d1b4e", "0x0f3b4f"],
        "emoji": "🌙",
    },
    "stress_relief": {
        "headline": "STRESS RELIEF",
        "title_core": "Relaxing Meditation Music",
        "benefits": ["Stress Relief", "Anxiety Release", "Inner Peace"],
        "freq_label": "432Hz",
        "root_hz": 108.0, "beat_hz": 6.0, "noise": "ocean", "noise_gain": 0.13,
        "chords": [[0, 7, 12, 19], [5, 9, 12, 17], [-3, 4, 9, 16], [2, 7, 11, 14]],
        "queries": ["ocean waves beach", "calm sea sunset", "tropical beach aerial",
                    "waves slow motion", "sunset ocean", "turquoise water"],
        "colors": ["0x0e4d64", "0x137177", "0x188977", "0x1d9a6c"],
        "emoji": "🌊",
    },
    "healing_528": {
        "headline": "528Hz HEALING",
        "title_core": "528Hz Healing Frequency Meditation",
        "benefits": ["Positive Energy", "Deep Healing", "Let Go of Negativity"],
        "freq_label": "528Hz",
        "root_hz": 132.0, "beat_hz": 7.0, "noise": "wind", "noise_gain": 0.06,
        "chords": [[0, 7, 12, 16], [5, 12, 16, 21], [-5, 7, 11, 14], [0, 4, 7, 12]],
        "tone_hz": 528.0,
        "queries": ["golden light forest", "sun rays clouds", "flower blooming macro",
                    "light particles", "sunrise mountains", "lotus flower"],
        "colors": ["0x3a1c71", "0xd76d77", "0xffaf7b", "0x7b4397"],
        "emoji": "✨",
    },
    "focus": {
        "headline": "DEEP FOCUS",
        "title_core": "Deep Focus Music",
        "benefits": ["Study & Work", "Concentration", "Flow State"],
        "freq_label": "Alpha Waves",
        "root_hz": 110.0, "beat_hz": 10.0, "noise": "pink", "noise_gain": 0.05,
        "chords": [[0, 7, 14, 19], [-4, 3, 10, 15], [-7, 0, 7, 12], [-2, 5, 9, 14]],
        "queries": ["forest stream", "misty forest", "waterfall slow", "green leaves rain",
                    "mountain lake", "zen garden"],
        "colors": ["0x0b3d2e", "0x1e5f46", "0x2f7a5a", "0x123524"],
        "emoji": "🌿",
    },
    "morning": {
        "headline": "MORNING MEDITATION",
        "title_core": "Morning Meditation Music",
        "benefits": ["Positive Energy", "Start Your Day Calm", "Gratitude"],
        "freq_label": "432Hz",
        "root_hz": 108.0, "beat_hz": 8.0, "noise": "wind", "noise_gain": 0.05,
        "chords": [[0, 4, 7, 12], [5, 9, 12, 16], [7, 11, 14, 19], [-3, 4, 9, 12]],
        "queries": ["sunrise meadow", "morning mist mountains", "sunrise clouds timelapse",
                    "dew drops grass", "birds sunrise", "field flowers sunrise"],
        "colors": ["0xffb75e", "0xed8f03", "0xf7d794", "0x86a8e7"],
        "emoji": "☀️",
    },
}


# ── Small helpers ──────────────────────────────────────────────────────────────

def _run(cmd: list[str]) -> None:
    """Run ffmpeg/ffprobe; write to <out>.part and rename only on success."""
    out = Path(cmd[-1])
    part = out.with_name(f"{out.stem}.part{out.suffix}")
    cmd = [FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error"] + cmd[:-1] + [str(part)]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {res.stderr[-2500:]}")
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)


def _duration(path: Path) -> float:
    res = subprocess.run(
        [FFPROBE_EXE, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def _fmt_duration(minutes: int) -> str:
    """90 -> '1.5 Hours', 60 -> '1 Hour', 180 -> '3 Hours', 45 -> '45 Minutes'."""
    if minutes < 60:
        return f"{minutes} Minutes"
    hours = minutes / 60
    if hours == int(hours):
        return f"{int(hours)} Hour{'s' if hours > 1 else ''}"
    return f"{hours:g} Hours"


def _theme_files(base: Path, theme: str, exts: set[str]) -> list[Path]:
    """Files in base/<theme>/ if any, otherwise loose files directly in base/."""
    for d in (base / theme, base):
        if d.is_dir():
            files = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in exts)
            if files:
                return files
    return []


# ═════════════════════════════════════════════════════════════════════════════
# Music
# ═════════════════════════════════════════════════════════════════════════════

def build_music(theme_key: str, total_s: float, out: Path, work: Path, seed: int) -> str:
    """Create *out* (AAC, exactly total_s long with fade in/out). Returns a credits line."""
    if out.exists():
        logger.info("Music cache hit")
        return (work / "music_source.txt").read_text(encoding="utf-8") if (work / "music_source.txt").exists() else ""
    work.mkdir(parents=True, exist_ok=True)
    tracks = _theme_files(MUSIC_DIR, theme_key, _AUDIO_EXT)
    fade_out_st = max(0.0, total_s - 15)
    fades = f"afade=t=in:d=8,afade=t=out:st={fade_out_st:.2f}:d=15"

    if tracks:
        logger.info(f"Using {len(tracks)} of your music track(s) from {tracks[0].parent}")
        rng = random.Random(seed)
        order: list[Path] = []
        acc = 0.0
        while acc < total_s + 30:
            batch = tracks[:]
            rng.shuffle(batch)
            for t in batch:
                order.append(t)
                acc += max(_duration(t), 1.0)
        # Normalise every track to the same format, then concat with short cross-fades.
        norm = []
        for i, t in enumerate(dict.fromkeys(order)):
            dst = work / f"track_{i:02d}.wav"
            if not dst.exists():
                _run(["-i", str(t), "-vn", "-ar", str(SR), "-ac", "2",
                      "-af", "loudnorm=I=-20:TP=-2:LRA=11", str(dst)])
            norm.append((t, dst))
        lookup = dict(norm)
        listing = work / "tracks.txt"
        listing.write_text("".join(f"file '{lookup[t].as_posix()}'\n" for t in order), encoding="utf-8")
        _run(["-f", "concat", "-safe", "0", "-i", str(listing), "-t", f"{total_s:.2f}",
              "-af", fades, "-c:a", "aac", "-b:a", "192k", str(out)])
        credits = "Music:\n" + "\n".join(f"  {t.stem}" for t in tracks)
        sidecar = [t.with_suffix(".txt") for t in tracks if t.with_suffix(".txt").exists()]
        if sidecar:
            credits += "\n" + "\n".join(s.read_text(encoding="utf-8").strip() for s in sidecar)
    else:
        logger.info("No music in music/meditation/ — synthesizing an original ambient score")
        cycle = work / "ambient_cycle.wav"
        if not cycle.exists():
            synthesize_ambient(THEMES[theme_key], cycle, seed=seed)
        _run(["-stream_loop", "-1", "-i", str(cycle), "-t", f"{total_s:.2f}",
              "-af", f"volume=-6dB,{fades}",   # ≈ -18 LUFS: calm, not loud
              "-c:a", "aac", "-b:a", "192k", str(out)])
        credits = "Music: original ambient score generated for this video (royalty-free)."
    (work / "music_source.txt").write_text(credits, encoding="utf-8")
    return credits


def synthesize_ambient(theme: dict, out: Path, seed: int = 0,
                       cycle_s: float = 480.0, chunk_s: float = 20.0) -> None:
    """
    Write a seamlessly-looping stereo WAV of *cycle_s* seconds.

    Every oscillator frequency is rounded to a whole number of cycles per
    loop and every envelope is periodic over the loop, so repeating the
    file (ffmpeg -stream_loop) has no click or jump at the seam.
    """
    rng = np.random.default_rng(seed)
    n_total = int(cycle_s * SR)
    df = 1.0 / cycle_s                       # frequency grid that loops seamlessly

    def q(f: float) -> float:                # quantise to the loop grid
        return round(f / df) * df

    root = theme["root_hz"]
    chords = [list(c) for c in theme["chords"]]
    rot = int(rng.integers(0, len(chords)))
    chords = chords[rot:] + chords[:rot]
    for c in chords:                      # open up the voicing differently each video
        k = int(rng.integers(0, len(c)))
        c[k] += 12 if c[k] < 12 else -12
    n_ch = len(chords)
    span = cycle_s / n_ch                     # each chord's centre spacing

    # Pad voices: (freq_L, freq_R, chord index, gain, lfo_freq, lfo_phase)
    voices = []
    for ci, chord in enumerate(chords):
        for vi, semi in enumerate(chord):
            f = root * 2 ** (semi / 12)
            detune = q(0.18 + 0.07 * vi)
            voices.append((q(f), q(f) + detune, ci, 0.22 / (1 + 0.35 * vi),
                           q(rng.uniform(0.02, 0.07)), rng.uniform(0, 2 * np.pi)))
    sub = q(root / 2)

    # Binaural carrier (left/right differ by beat_hz; needs headphones to be felt).
    carrier = q(theme.get("tone_hz", root * 2))
    beat = q(theme["beat_hz"])

    # Singing-bowl strikes, all decaying before the loop seam.
    strikes = []
    t0 = rng.uniform(8, 20)
    while t0 < cycle_s - 25:
        strikes.append((t0, root * 4 * 2 ** (rng.choice([0, 7, 12]) / 12), rng.uniform(0.05, 0.09)))
        t0 += rng.uniform(35, 70)

    # Periodic noise texture (FFT-synthesised noise is inherently periodic).
    noise_len = int(60 * SR)                 # 60 s divides the 480 s cycle
    noise = _noise_texture(theme["noise"], noise_len, rng)
    noise_gain = theme["noise_gain"]

    buf = np.zeros((n_total, 2), dtype=np.float32)
    two_pi = 2 * np.pi
    step = int(chunk_s * SR)
    for s0 in range(0, n_total, step):
        n = min(step, n_total - s0)
        t = (s0 + np.arange(n)) / SR
        L = np.zeros(n)
        R = np.zeros(n)
        # chord cross-fade weights: raised cosines centred on each chord, periodic
        for fL, fR, ci, g, lf, lp in voices:
            centre = (ci + 0.5) * span
            d = (t - centre + cycle_s / 2) % cycle_s - cycle_s / 2
            w = 0.5 * (1 + np.cos(np.pi * np.clip(d / span, -1, 1)))
            amp = g * w * (0.75 + 0.25 * np.sin(two_pi * lf * t + lp))
            # soft "warm" timbre: fundamental + quiet 2nd/3rd partials
            L += amp * (np.sin(two_pi * fL * t) + 0.18 * np.sin(two_pi * 2 * fL * t)
                        + 0.06 * np.sin(two_pi * 3 * fL * t))
            R += amp * (np.sin(two_pi * fR * t) + 0.18 * np.sin(two_pi * 2 * fR * t)
                        + 0.06 * np.sin(two_pi * 3 * fR * t))
        drone = 0.16 * np.sin(two_pi * sub * t) * (0.85 + 0.15 * np.sin(two_pi * q(0.03) * t))
        L += drone
        R += drone
        L += 0.05 * np.sin(two_pi * carrier * t)
        R += 0.05 * np.sin(two_pi * (carrier + beat) * t)
        for ts, f, g in strikes:
            m = (t >= ts) & (t < ts + 25)
            if m.any():
                tt = t[m] - ts
                env = np.exp(-tt / 6.0) * (1 - np.exp(-tt * 40))
                tone = (np.sin(two_pi * f * tt) + 0.45 * np.sin(two_pi * f * 2.76 * tt) * np.exp(-tt / 3)
                        + 0.2 * np.sin(two_pi * f * 5.4 * tt) * np.exp(-tt / 1.5))
                L[m] += g * env * tone
                R[m] += g * env * tone * 0.9
        idx = (s0 + np.arange(n)) % noise_len
        L += noise_gain * noise[idx, 0]
        R += noise_gain * noise[idx, 1]
        buf[s0:s0 + n, 0] = L
        buf[s0:s0 + n, 1] = R

    # Gentle level: peak -3 dBFS, then soft-clip safety.
    buf /= max(1e-9, float(np.abs(buf).max())) / 0.7
    buf = np.tanh(buf * 1.1) / np.tanh(1.1)
    pcm = (buf * 32767 * 0.95).astype(np.int16)
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())
    logger.info(f"Synthesized {cycle_s:.0f}s ambient cycle → {out.name}")


def _noise_texture(kind: str, n: int, rng: np.random.Generator) -> np.ndarray:
    """Periodic stereo noise shaped like rain / ocean / wind / pink, peak ~1."""
    freqs = np.fft.rfftfreq(n, 1 / SR)
    f = np.maximum(freqs, 1.0)
    if kind == "rain":
        shape = (1 / np.sqrt(f)) * np.exp(-((np.log(f) - np.log(3500)) ** 2) / 3)
    elif kind == "ocean":
        shape = 1 / f * (f < 3000)
    elif kind == "wind":
        shape = np.exp(-((np.log(f) - np.log(500)) ** 2) / 0.8)
    else:  # pink
        shape = 1 / np.sqrt(f)
    shape[0] = 0
    out = np.zeros((n, 2), dtype=np.float32)
    for ch in range(2):
        spec = shape * np.exp(1j * rng.uniform(0, 2 * np.pi, len(freqs)))
        x = np.fft.irfft(spec, n)
        out[:, ch] = x / max(1e-12, np.abs(x).max())
    t = np.arange(n) / SR
    if kind == "ocean":               # waves: swell every ~10 s (6 per 60 s loop)
        swell = 0.35 + 0.65 * (0.5 + 0.5 * np.sin(2 * np.pi * t / 10.0)) ** 2
        out *= swell[:, None].astype(np.float32)
    elif kind == "wind":              # slow gusts (periodic over the 60 s loop)
        gust = 0.5 + 0.5 * np.sin(2 * np.pi * t / 20.0) * np.sin(2 * np.pi * t / 30.0 + 1)
        out *= gust[:, None].astype(np.float32)
    return out


# ═════════════════════════════════════════════════════════════════════════════
# Visuals
# ═════════════════════════════════════════════════════════════════════════════

_GRADE = "eq=saturation=0.92:contrast=0.97:brightness=-0.02,vignette=PI/5"


def _segment_from_video(src: Path, dest: Path) -> None:
    """Slow a clip to 60 % speed, fill the frame, soften colours, loop-fill to SEGMENT_S."""
    _run(["-stream_loop", "-1", "-i", str(src), "-t", f"{SEGMENT_S:.2f}", "-an",
          "-vf", (f"setpts=PTS/0.6,scale={W}:{H}:force_original_aspect_ratio=increase,"
                  f"crop={W}:{H},fps={FPS},{_GRADE},format=yuv420p"),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(dest)])


def _segment_from_image(src: Path, dest: Path, idx: int) -> None:
    """Very slow Ken-Burns drift over a still image."""
    frames = int(SEGMENT_S * FPS)
    zin = idx % 2 == 0
    z = "1.0+0.12*on/{f}".format(f=frames) if zin else "1.12-0.12*on/{f}".format(f=frames)
    _run(["-loop", "1", "-i", str(src), "-t", f"{SEGMENT_S:.2f}",
          "-vf", (f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},"
                  f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={FPS},"
                  f"{_GRADE},format=yuv420p"),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(dest)])


def _segment_procedural(theme: dict, dest: Path, idx: int) -> None:
    """Slowly flowing colour gradients — no network or assets needed."""
    cols = theme["colors"][idx % 4:] + theme["colors"][:idx % 4]
    _run(["-f", "lavfi", "-i",
          (f"gradients=s={W // 4}x{H // 4}:r={FPS}:d={SEGMENT_S}:speed=0.004:nb_colors=4:"
           f"c0={cols[0]}:c1={cols[1]}:c2={cols[2]}:c3={cols[3]}:type=radial:seed={idx}"),
          "-vf", f"gblur=sigma=6,scale={W}:{H}:flags=bicubic,noise=alls=3:allf=t,vignette=PI/4,format=yuv420p",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", str(dest)])


def _pexels_clips(theme: dict, clips_dir: Path, want: int) -> list[Path]:
    if not PEXELS_API_KEY:
        return []
    from visuals import _best_url, _search_pexels, _stream_download
    clips_dir.mkdir(parents=True, exist_ok=True)
    have = sorted(clips_dir.glob("px_*.mp4"))
    if len(have) >= want:
        return have[:want]
    seen: set[int] = set()
    per_query = max(2, -(-want // len(theme["queries"])))
    got = list(have)
    for query in theme["queries"]:
        if len(got) >= want:
            break
        taken = 0
        for v in _search_pexels(query, per_page=15):
            if taken >= per_query or len(got) >= want:
                break
            if v.get("id") in seen or v.get("duration", 0) < 8:
                continue
            url = _best_url(v)
            if not url:
                continue
            dest = clips_dir / f"px_{len(got):02d}_{v['id']}.mp4"
            try:
                _stream_download(url, dest)
                seen.add(v["id"])
                got.append(dest)
                taken += 1
                logger.info(f"  ↓ Pexels '{query}' id={v['id']}")
            except Exception as exc:
                logger.warning(f"  Pexels download failed: {exc}")
    return got


THEME_SCENES = {
    "deep_sleep": ["moonlit_lake", "aurora", "cosmic"],
    "stress_relief": ["sunset_ocean", "moonlit_lake", "misty_forest", "aurora"],
    "healing_528": ["cosmic", "sunset_ocean", "aurora", "misty_forest"],
    "focus": ["misty_forest", "moonlit_lake", "aurora"],
    "morning": ["misty_forest", "sunset_ocean", "moonlit_lake"],
}


def build_painted_loop(theme_key: str, out_dir: Path, seed: int,
                       show_s: float = 120.0, xfade_s: float = 6.0) -> tuple[Path, str]:
    """
    Paint the theme's animated scenes (meditation_scenes.py), show each for
    *show_s* seconds and cross-fade between them. The cycle ends by fading back
    into the first scene at exactly the moment it started, so repeating the
    loop for 90 minutes has no visible seam.
    """
    from concurrent.futures import ProcessPoolExecutor

    from meditation_scenes import render_scene
    names = list(THEME_SCENES.get(theme_key, ["moonlit_lake", "aurora", "cosmic"]))
    random.Random(seed).shuffle(names)
    scene_dir = out_dir / "scenes"
    scene_dir.mkdir(parents=True, exist_ok=True)
    paths = [scene_dir / f"{n}.mp4" for n in names]
    todo = [(n, p, seed + i) for i, (n, p) in enumerate(zip(names, paths)) if not p.exists()]
    if todo:
        logger.info(f"Painting {len(todo)} animated scene(s) in parallel: {[t[0] for t in todo]}")
        with ProcessPoolExecutor(max_workers=len(todo)) as ex:
            for fut in [ex.submit(render_scene, *t) for t in todo]:
                fut.result()

    seg_dir = out_dir / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    plan = [(paths[0], xfade_s, show_s)] + [(p, 0.0, show_s) for p in paths[1:]] + [(paths[0], 0.0, xfade_s)]
    segs = []
    for i, (src, start, dur) in enumerate(plan):
        dest = seg_dir / f"painted_{i:02d}.mp4"
        if not dest.exists():
            _run(["-stream_loop", "-1", "-i", str(src), "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-an",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(dest)])
        segs.append((dest, dur))

    inputs: list[str] = []
    for s, _ in segs:
        inputs += ["-i", str(s)]
    chain, prev, length = [], "[0:v]", segs[0][1]
    for i in range(1, len(segs)):
        chain.append(f"{prev}[{i}:v]xfade=transition=fade:duration={xfade_s}:offset={length - xfade_s:.3f}[x{i}]")
        prev = f"[x{i}]"
        length += segs[i][1] - xfade_s
    chain.append(f"{prev}format=yuv420p[v]")
    loop = out_dir / "loop.mp4"
    _run(inputs + ["-filter_complex", ";".join(chain), "-map", "[v]",
                   "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-tune", "film",
                   "-g", str(FPS * 4), "-r", str(FPS), "-movflags", "+faststart", str(loop)])
    credits = "Visuals: original animated artwork made for this video."
    (out_dir / "visual_source.txt").write_text(credits, encoding="utf-8")
    logger.info(f"Visual loop: {length / 60:.1f} min seamless cycle of {len(names)} scenes")
    return loop, credits


def build_visual_loop(theme_key: str, out_dir: Path, n_scenes: int, seed: int) -> tuple[Path, str]:
    """Returns (loop.mp4, credits line)."""
    loop = out_dir / "loop.mp4"
    theme = THEMES[theme_key]
    if loop.exists():
        logger.info("Visual loop cache hit")
        src = out_dir / "visual_source.txt"
        return loop, src.read_text(encoding="utf-8") if src.exists() else ""

    seg_dir = out_dir / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    user_media = _theme_files(ASSET_DIR, theme_key, _IMAGE_EXT | _VIDEO_EXT)
    if user_media:
        sources, credits = user_media, "Visuals: channel's own footage/images."
        logger.info(f"Using {len(user_media)} of your image/video file(s) from {user_media[0].parent}")
    else:
        sources = _pexels_clips(theme, out_dir / "clips", n_scenes)
        if not sources:
            logger.info("No assets / PEXELS_API_KEY — painting animated scenes")
            return build_painted_loop(theme_key, out_dir, seed)
        credits = "Footage: Pexels (pexels.com) — free stock video."
    random.Random(seed).shuffle(sources)

    segments: list[Path] = []
    for i in range(n_scenes):
        dest = seg_dir / f"seg_{i:02d}.mp4"
        if not dest.exists():
            try:
                if sources:
                    src = sources[i % len(sources)]
                    if src.suffix.lower() in _IMAGE_EXT:
                        _segment_from_image(src, dest, i)
                    else:
                        _segment_from_video(src, dest)
                else:
                    _segment_procedural(theme, dest, i)
            except Exception as exc:
                logger.warning(f"Scene {i} failed ({exc}); using procedural scene")
                _segment_procedural(theme, dest, i)
        segments.append(dest)
        logger.info(f"  scene {i + 1}/{n_scenes} ready")

    # Cross-fade all scenes into one cycle; dip from/to black at the seam.
    inputs: list[str] = []
    for s in segments:
        inputs += ["-i", str(s)]
    chain, prev = [], "[0:v]"
    for i in range(1, len(segments)):
        offset = i * (SEGMENT_S - XFADE_S)
        lbl = f"[x{i}]"
        chain.append(f"{prev}[{i}:v]xfade=transition=fade:duration={XFADE_S}:offset={offset:.2f}{lbl}")
        prev = lbl
    loop_len = len(segments) * (SEGMENT_S - XFADE_S) + XFADE_S
    chain.append(f"{prev}fade=t=in:d=2,fade=t=out:st={loop_len - 2:.2f}:d=2,format=yuv420p[v]")
    _run(inputs + ["-filter_complex", ";".join(chain), "-map", "[v]",
                   "-c:v", "libx264", "-preset", "medium", "-crf", "21",
                   "-g", str(FPS * 4), "-r", str(FPS), "-movflags", "+faststart", str(loop)])
    (out_dir / "visual_source.txt").write_text(credits, encoding="utf-8")
    logger.info(f"Visual loop: {loop_len / 60:.1f} min from {len(segments)} scenes")
    return loop, credits


def mux_final(loop: Path, music: Path, total_s: float, out: Path) -> None:
    if out.exists():
        logger.info("Final video cache hit")
        return
    logger.info(f"Muxing {total_s / 60:.0f}-minute video (stream copy)…")
    _run(["-stream_loop", "-1", "-i", str(loop), "-i", str(music),
          "-map", "0:v", "-map", "1:a", "-c", "copy", "-t", f"{total_s:.2f}",
          "-movflags", "+faststart", str(out)])


# ═════════════════════════════════════════════════════════════════════════════
# Thumbnail + SEO
# ═════════════════════════════════════════════════════════════════════════════

def build_thumbnail(loop: Path, theme: dict, minutes: int, out: Path) -> None:
    if out.exists():
        return
    from PIL import Image, ImageDraw, ImageFilter
    from thumb import _font, save_thumbnail_jpeg

    frame = out.with_name("_frame.jpg")
    try:
        _run(["-ss", f"{SEGMENT_S * 1.5:.1f}", "-i", str(loop), "-frames:v", "1",
              "-vf", "scale=1280:720", str(frame)])
        from PIL import ImageEnhance
        img = ImageEnhance.Color(Image.open(frame).convert("RGB")).enhance(1.25)
    except Exception:
        img = Image.new("RGB", (1280, 720), "#1b2a5c")
    finally:
        frame.unlink(missing_ok=True)

    # Darken lower half for legibility.
    shade = Image.new("L", img.size, 0)
    d = ImageDraw.Draw(shade)
    for y in range(img.height):
        d.line([(0, y), (img.width, y)], fill=int(170 * max(0, (y / img.height) - 0.5) / 0.5))
    img = Image.composite(Image.new("RGB", img.size, "black"), img, shade)

    head = theme["headline"]
    size = 150 if len(head) <= 11 else 112
    font_h, font_s = _font(size), _font(58)
    sub = f"{_fmt_duration(minutes).upper()}  •  {theme['freq_label'].upper()}"

    def centred(draw, text, font, y):
        w = draw.textbbox((0, 0), text, font=font)[2]
        return ((img.width - w) // 2, y)

    # Soft glow behind the headline.
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    yh = img.height - size - 150
    gd.text(centred(gd, head, font_h, yh), head, font=font_h, fill=(255, 236, 190, 220))
    glow = glow.filter(ImageFilter.GaussianBlur(18))
    img = Image.alpha_composite(img.convert("RGBA"), glow)
    draw = ImageDraw.Draw(img)
    draw.text(centred(draw, head, font_h, yh), head, font=font_h, fill="white",
              stroke_width=3, stroke_fill=(20, 20, 40))
    draw.text(centred(draw, sub, font_s, img.height - 115), sub, font=font_s,
              fill=(255, 225, 150), stroke_width=2, stroke_fill=(0, 0, 0))
    save_thumbnail_jpeg(img, out)


def build_seo(theme_key: str, minutes: int, credits: str, seed: int,
              avoid: set[str] | None = None) -> dict:
    """Titles/descriptions in the shape the large long-form meditation channels use."""
    th = THEMES[theme_key]
    rng = random.Random(seed)
    dur = _fmt_duration(minutes)
    b = th["benefits"]
    templates = [
        f"{th['title_core']} {th['emoji']} {dur} | {b[0]}, {b[1]} | {th['freq_label']}",
        f"{dur} {th['title_core']} {th['emoji']} {b[0]} • {b[2]} • {th['freq_label']}",
        f"{th['title_core']} for {b[0]} {th['emoji']} {th['freq_label']} | {dur} of {b[2]}",
        f"{th['emoji']} {b[0]} in Minutes | {dur} {th['title_core']} | {th['freq_label']}",
        f"{th['title_core']} ({dur}) {th['emoji']} {b[1]} & {b[2]} • {th['freq_label']}",
        f"Let Go of Everything {th['emoji']} {th['title_core']} for {b[0]} | {dur}",
        f"{dur} of Pure Calm {th['emoji']} {th['title_core']} • {b[1]} • {th['freq_label']}",
        f"{th['title_core']} {th['emoji']} {b[2]} & {b[0]} | {th['freq_label']} | {dur}",
    ]
    titles = [t if len(t) <= 100 else t[:97].rstrip() + "…" for t in templates]
    rng.shuffle(titles)
    fresh = [t for t in titles if t not in (avoid or set())]
    if fresh:
        titles = fresh + [t for t in titles if t not in fresh]
    title = titles[0]

    noun = {"rain": "soft rain", "ocean": "ocean waves", "wind": "gentle wind", "pink": "soft ambience"}[th["noise"]]
    desc = "\n".join([
        f"{th['emoji']} {dur} of {th['title_core'].lower()} to help with {b[0].lower()}, "
        f"{b[1].lower()} and {b[2].lower()}.",
        "",
        f"Calm ambient pads, {noun} and {th['freq_label']} tones flow through slow, peaceful "
        "scenes, with no talking and no sudden sounds, so you can close your eyes and let go.",
        "🎧 Headphones recommended: the binaural layer works best in stereo.",
        "",
        "✨ Use it for:",
        *[f"• {x}" for x in b],
        "• Meditation, yoga & breathwork",
        "• Reading, studying or background calm",
        "",
        "💬 Where are you listening from tonight? Tell me in the comments.",
        "🔔 Subscribe for a new long meditation every week, and save this to your playlist "
        "so it's ready when you need it.",
        "",
        "⚠️ Do not listen while driving or operating machinery.",
        "",
        credits.strip(),
    ])
    base_tags = ["meditation music", "relaxing music", "calm music", "sleep music",
                 "stress relief music", "healing music", "ambient music", "binaural beats",
                 "deep relaxation", "peaceful music", "no talking"]
    theme_tags = [th["title_core"].lower(), th["freq_label"].lower(), f"{dur.lower()} meditation",
                  *[x.lower() for x in b]]
    tags = list(dict.fromkeys(theme_tags + base_tags))[:15]
    hashtags = ["#meditation", "#relaxingmusic",
                "#sleepmusic" if theme_key == "deep_sleep" else "#healingmusic"]
    return {
        "keyword": f"{th['title_core']} {dur}",
        "title": title,
        "title_alternatives": titles[1:],
        "description": desc,
        "tags": tags,
        "hashtags": hashtags,
        "category_id": "10",                # Music
        "playlist": f"{th['title_core']} — Long Meditations",
        "engagement_comment": f"{th['emoji']} What brought you here today — sleep, stress or focus? "
                              "I hope this gives you a calm moment.",
    }


# ═════════════════════════════════════════════════════════════════════════════
# Orchestration
# ═════════════════════════════════════════════════════════════════════════════

MEDITATION_OUTPUT = BASE_DIR / "output_meditation_scenes"


def produce(theme_key: str, minutes: int, scenes: int | None = None, seed: int | None = None,
            out_dir: Path | None = None, avoid_titles: set[str] | None = None) -> Path:
    """Render one complete video into *out_dir* (resumable). Returns the folder.

    Never uploads. Publishing to the meditation channel is meditation_channel.py's job.
    """
    if theme_key not in THEMES:
        raise SystemExit(f"Unknown theme '{theme_key}'. Choose from: {', '.join(THEMES)}")
    if not shutil.which(FFMPEG_EXE) and not Path(FFMPEG_EXE).exists():
        raise SystemExit("ffmpeg not found")
    total_s = minutes * 60.0
    if out_dir is None:
        out_dir = MEDITATION_OUTPUT / f"{theme_key}_{minutes}m"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_file = out_dir / "meditation.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    seed = meta.get("seed", seed if seed is not None else random.randrange(1_000_000))

    # ~16 scenes ≈ 7 min cycle; fewer for short previews.
    if scenes is None:
        scenes = max(2, min(18, int(total_s // (SEGMENT_S - XFADE_S))))
    atomic_write_text(meta_file, json.dumps(
        {"theme": theme_key, "minutes": minutes, "seed": seed, "scenes": scenes}, indent=2))

    logger.info(f"=== Meditation video: {theme_key}, {minutes} min, {scenes} scenes, seed {seed} ===")
    music_credit = build_music(theme_key, total_s, out_dir / "music.m4a", out_dir / "music_work", seed)
    loop, visual_credit = build_visual_loop(theme_key, out_dir, scenes, seed)
    video = out_dir / "video.mp4"
    mux_final(loop, out_dir / "music.m4a", total_s, video)
    build_thumbnail(loop, THEMES[theme_key], minutes, out_dir / "thumbnail.jpg")

    credits = f"{music_credit}\n{visual_credit}"
    atomic_write_text(out_dir / "credits.txt", credits)
    seo_file = out_dir / "seo.json"
    if seo_file.exists():
        seo = json.loads(seo_file.read_text(encoding="utf-8"))
    else:
        seo = build_seo(theme_key, minutes, credits, seed, avoid_titles or set())
        atomic_write_text(seo_file, json.dumps(seo, indent=2, ensure_ascii=False))

    actual = _duration(video)
    logger.info(f"Video ready: {video}  ({actual / 60:.1f} min, {video.stat().st_size / 1e9:.2f} GB)")
    logger.info(f"Title: {seo['title']}")

    return out_dir


def main() -> None:
    from config import setup_logging
    setup_logging()
    p = argparse.ArgumentParser(
        description="Render one long-form meditation video (no voice, no upload). "
                    "For the automated channel use meditation_channel.py.")
    p.add_argument("--theme", default="deep_sleep", help=f"one of: {', '.join(THEMES)}")
    p.add_argument("--minutes", type=int, default=90, help="video length (default 90 = 1h30m)")
    p.add_argument("--scenes", type=int, default=None, help="number of visual scenes in the loop")
    p.add_argument("--seed", type=int, default=None, help="fix randomness (music + scene order)")
    p.add_argument("--out", type=Path, default=None, help="output folder")
    p.add_argument("--list-themes", action="store_true")
    a = p.parse_args()
    if a.list_themes:
        for k, v in THEMES.items():
            print(f"{k:15s} {v['title_core']}  ({v['freq_label']}, {v['noise']})")
        return
    if not 1 <= a.minutes <= 600:
        sys.exit("--minutes must be 1–600")
    out = produce(a.theme, a.minutes, a.scenes, a.seed, a.out)
    print(f"Done: {out / 'video.mp4'}")


if __name__ == "__main__":
    main()
