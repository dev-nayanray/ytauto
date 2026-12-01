"""
Render a long meditation video (30–60+ minutes) from still images + soundtrack.

Plan: the video is split into segments of settings.seconds_per_image each.
Every segment shows one image with a very slow zoom (alternating in/out and
drifting left/right so repeated images never look identical) and fades
through black into the next. Segments are rendered one by one (so a crash
resumes where it stopped — finished segments are reused), joined with the
concat demuxer without re-encoding, and muxed with the soundtrack.

Render time scales with length: "slow_zoom" at 1080p/24 fps is roughly
real-time to 3x real-time on a typical desktop CPU; motion="static" is
several times faster.
"""
from __future__ import annotations

import json
import logging
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class Segment:
    index: int
    image: Path
    duration_s: float
    motion: str            # zoom_in | zoom_out | static


def plan_segments(images: list[Path], duration_s: float, seconds_per_image: float,
                  motion: str = "slow_zoom", fade_s: float = 3.0) -> list[Segment]:
    """Cover exactly *duration_s* with segments, cycling through *images*."""
    if not images:
        raise ValueError("no images to render")
    n = max(1, math.ceil(duration_s / seconds_per_image))
    durs = [float(seconds_per_image)] * n
    durs[-1] = duration_s - seconds_per_image * (n - 1)
    if n > 1 and durs[-1] < fade_s * 2 + 2:       # a too-short last segment joins the previous one
        tail = durs.pop()
        durs[-1] += tail
        n -= 1
    segs = []
    for i, d in enumerate(durs):
        img = images[i % len(images)]
        lap = i // len(images)                      # how many times we've cycled
        if motion == "static":
            m = "static"
        else:
            m = "zoom_in" if (i + lap) % 2 == 0 else "zoom_out"
        segs.append(Segment(i, img, d, m))
    return segs


def _segment_filter(seg: Segment, width: int, height: int, fps: int, fade_s: float) -> str:
    frames = max(1, int(round(seg.duration_s * fps)))
    fade_s = min(fade_s, seg.duration_s / 3)
    fades = f"fade=t=in:st=0:d={fade_s:.2f},fade=t=out:st={seg.duration_s - fade_s:.2f}:d={fade_s:.2f}"
    if seg.motion == "static":
        return f"scale={width}:{height}:flags=lanczos,format=yuv420p,{fades}"
    # Zoom by ~8% over the segment; drift direction alternates with the index.
    zmax = 0.08
    if seg.motion == "zoom_in":
        z = f"1+{zmax}*on/{frames}"
    else:
        z = f"1+{zmax}-{zmax}*on/{frames}"
    drift = "+1" if seg.index % 2 == 0 else "-1"
    x = f"(iw-iw/zoom)/2{drift}*(iw-iw/zoom)/2*on/{frames}*0.6"
    y = "(ih-ih/zoom)/2"
    return (f"scale={width * 2}:{height * 2}:flags=lanczos,"          # oversample → smoother zoom
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={width}x{height}:fps={fps},"
            f"format=yuv420p,{fades}")


def render_segment(seg: Segment, dest: Path, s) -> Path:
    from assemble import _ffmpeg
    if dest.exists() and dest.stat().st_size > 0:
        return dest                                   # resume: already rendered
    _ffmpeg(
        "-loop", "1", "-framerate", str(s.fps), "-t", f"{seg.duration_s:.3f}", "-i", str(seg.image),
        "-vf", _segment_filter(seg, s.width, s.height, s.fps, s.fade_seconds),
        "-r", str(s.fps), "-t", f"{seg.duration_s:.3f}",
        "-c:v", "libx264", "-preset", s.preset, "-crf", str(getattr(s, "video_crf", s.crf)), "-tune", "stillimage",
        "-g", str(s.fps * 4), "-pix_fmt", "yuv420p", "-an",
        str(dest),
    )
    return dest


def render_video(segments: list[Segment], soundtrack: Path, dest: Path, work: Path, s,
                 progress=None) -> Path:
    """Render every segment, concat them and mux the soundtrack. Returns *dest*."""
    from assemble import _ffmpeg
    seg_dir = work / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    clips = []
    for seg in segments:
        clip = seg_dir / f"seg_{seg.index:04d}.mp4"
        render_segment(seg, clip, s)
        clips.append(clip)
        if progress:
            progress(seg.index + 1, len(segments))
    concat = work / "segments.txt"
    concat.write_text("".join(f"file '{c.resolve().as_posix()}'\n" for c in clips), encoding="utf-8")
    total = sum(sg.duration_s for sg in segments)
    _ffmpeg("-f", "concat", "-safe", "0", "-i", str(concat), "-i", str(soundtrack),
            "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "copy",
            "-t", f"{total:.3f}", "-movflags", "+faststart", str(dest))
    return dest


# ── quality checks ──────────────────────────────────────────────────────────────

def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,width,height", "-of", "json", str(path)],
                         capture_output=True, text=True)
    data = json.loads(out.stdout or "{}")
    v = next((st for st in data.get("streams", []) if st.get("codec_type") == "video"), {})
    a = next((st for st in data.get("streams", []) if st.get("codec_type") == "audio"), None)
    return {"duration": float(data.get("format", {}).get("duration", 0) or 0),
            "width": v.get("width"), "height": v.get("height"), "has_audio": a is not None}


def mean_volume_db(path: Path, start_s: float, length_s: float = 30.0) -> float:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-ss", f"{start_s:.1f}", "-t", f"{length_s:.1f}",
                          "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True)
    for line in out.stderr.splitlines():
        if "mean_volume:" in line:
            try:
                return float(line.split("mean_volume:")[1].split("dB")[0])
            except ValueError:
                pass
    return -91.0


def check_video(path: Path, expected_s: float, s, images: list[Path]) -> tuple[bool, list[str]]:
    """Sanity checks before upload. Returns (ok, reasons)."""
    from PIL import Image, ImageStat
    reasons = []
    info = probe(path)
    if abs(info["duration"] - expected_s) > 3:
        reasons.append(f"duration {info['duration']:.0f}s differs from planned {expected_s:.0f}s")
    if not (s.min_minutes * 60 - 3 <= info["duration"] <= s.max_minutes * 60 + 3):
        reasons.append(f"duration {info['duration'] / 60:.1f} min is outside {s.min_minutes}–{s.max_minutes} min")
    if (info["width"], info["height"]) != (s.width, s.height):
        reasons.append(f"resolution {info['width']}x{info['height']} != {s.width}x{s.height}")
    if not info["has_audio"]:
        reasons.append("no audio track")
    else:
        for at in (min(60.0, info["duration"] / 4), info["duration"] / 2):
            vol = mean_volume_db(path, at)
            if vol < -50:
                reasons.append(f"audio is near-silent around {at / 60:.0f} min ({vol:.0f} dB)")
                break
    dark = [p.name for p in images if ImageStat.Stat(Image.open(p).convert("L")).mean[0] < 6]
    # One dark scene (real night footage: stars, snow at night) is normal for sleep videos;
    # only hold the video when most of what viewers would see is black.
    if dark and len(dark) * 2 > len(images):
        reasons.append(f"{len(dark)} of {len(images)} scene(s) are almost completely black")
    elif dark:
        logger.info(f"Quality check: {len(dark)} of {len(images)} scene(s) are very dark (allowed)")
    return (not reasons), reasons


# ── animated scenes (visual_mode = "animated") ───────────────────────────────────

def build_scene_loop(scene_clips: list[tuple[Path, float]], dest: Path, work: Path, s,
                     xfade_s: float = 6.0) -> float:
    """
    Cross-fade the rendered scene clips (each a seamless loop) into ONE visual
    cycle that itself loops seamlessly: the cycle starts on the first scene at
    t = xfade and ends by fading back into the first scene at that exact frame.
    Returns the cycle length in seconds.
    """
    from assemble import _ffmpeg
    seg_dir = work / "cycle"
    seg_dir.mkdir(parents=True, exist_ok=True)
    first = scene_clips[0][0]
    plan = [(first, xfade_s, scene_clips[0][1])] + [(p, 0.0, d) for p, d in scene_clips[1:]] + [(first, 0.0, xfade_s)]
    segs = []
    for i, (src, start, dur) in enumerate(plan):
        seg = seg_dir / f"part_{i:02d}.mp4"
        if not seg.exists():
            # Scale to the chosen resolution (animated scenes are painted at 1080p).
            _ffmpeg("-stream_loop", "-1", "-i", str(src), "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-an",
                    "-vf", f"scale={s.width}:{s.height}:flags=lanczos,fps={s.fps},format=yuv420p",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p", str(seg))
        segs.append((seg, dur))
    inputs: list[str] = []
    for seg, _ in segs:
        inputs += ["-i", str(seg)]
    chain, prev, length = [], "[0:v]", segs[0][1]
    for i in range(1, len(segs)):
        chain.append(f"{prev}[{i}:v]xfade=transition=fade:duration={xfade_s}:offset={length - xfade_s:.3f}[x{i}]")
        prev = f"[x{i}]"
        length += segs[i][1] - xfade_s
    chain.append(f"{prev}format=yuv420p[v]")
    crf = s.video_crf if hasattr(s, "video_crf") else min(s.crf, 21)
    # 4K at "medium" takes hours on a desktop CPU; "faster" keeps quality via the lower CRF.
    preset = "medium" if s.height <= 1440 else "faster"
    _ffmpeg(*inputs, "-filter_complex", ";".join(chain), "-map", "[v]", "-c:v", "libx264",
            "-preset", preset, "-crf", str(crf), "-tune", "film", "-g", str(s.fps * 2),
            "-bf", "2", "-profile:v", "high", "-r", str(s.fps), "-movflags", "+faststart", str(dest))
    return length


def mux_loop(loop: Path, soundtrack: Path, duration_s: float, dest: Path) -> Path:
    """Repeat the visual cycle under the soundtrack for the full length (stream copy, no re-encode)."""
    from assemble import _ffmpeg
    _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-i", str(soundtrack), "-map", "0:v", "-map", "1:a",
            "-c", "copy", "-t", f"{duration_s:.3f}", "-movflags", "+faststart", str(dest))
    return dest

