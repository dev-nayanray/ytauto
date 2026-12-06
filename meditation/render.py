"""
Render long meditation, rain ambience, 4K scenic film, and Quran recitation videos.

Supports all 4 competitor archetypes with single-pass bitrate-capped encoding:
  - ambient_room     : 1 continuous hero scene with calm-motion bitrate cap (8-10h 4K in ~4-8 GB)
  - scenic_film      : 12-40 unique 4K clips joined in memory-safe batched crossfades
  - deep_sleep_music : 2-5 dark-graded loops with optional gradual screen dimming / black screen
  - quran_recitation : serene visual loop with burned-in ayah-synced Arabic + English ASS subtitles
  - render_short()   : auto-cuts a 45s 1080x1920 vertical YouTube Short from the hero scene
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
    if n > 1 and durs[-1] < fade_s * 2 + 2:
        tail = durs.pop()
        durs[-1] += tail
        n -= 1
    segs = []
    for i, d in enumerate(durs):
        img = images[i % len(images)]
        lap = i // len(images)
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
    zmax = 0.08
    if seg.motion == "zoom_in":
        z = f"1+{zmax}*on/{frames}"
    else:
        z = f"1+{zmax}-{zmax}*on/{frames}"
    drift = "+1" if seg.index % 2 == 0 else "-1"
    x = f"(iw-iw/zoom)/2{drift}*(iw-iw/zoom)/2*on/{frames}*0.6"
    y = "(ih-ih/zoom)/2"
    return (f"scale={width * 2}:{height * 2}:flags=lanczos,"
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={width}x{height}:fps={fps},"
            f"format=yuv420p,{fades}")


def render_segment(seg: Segment, dest: Path, s) -> Path:
    from assemble import _ffmpeg
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    maxrate = getattr(s, "effective_maxrate_mbps", 8.0)
    _ffmpeg(
        "-loop", "1", "-framerate", str(s.fps), "-t", f"{seg.duration_s:.3f}", "-i", str(seg.image),
        "-vf", _segment_filter(seg, s.width, s.height, s.fps, s.fade_seconds),
        "-r", str(s.fps), "-t", f"{seg.duration_s:.3f}",
        "-c:v", "libx264", "-preset", s.preset, "-crf", str(getattr(s, "video_crf", s.crf)), "-tune", "stillimage",
        "-maxrate", f"{maxrate:.1f}M", "-bufsize", f"{maxrate * 2:.1f}M",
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
    from config import FFPROBE_EXE
    out = subprocess.run([FFPROBE_EXE, "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,width,height", "-of", "json", str(path)],
                         capture_output=True, text=True)
    data = json.loads(out.stdout or "{}")
    v = next((st for st in data.get("streams", []) if st.get("codec_type") == "video"), {})
    a = next((st for st in data.get("streams", []) if st.get("codec_type") == "audio"), None)
    return {"duration": float(data.get("format", {}).get("duration", 0) or 0),
            "width": v.get("width"), "height": v.get("height"), "has_audio": a is not None}


def mean_volume_db(path: Path, start_s: float, length_s: float = 30.0) -> float:
    from config import FFMPEG_EXE
    out = subprocess.run([FFMPEG_EXE, "-hide_banner", "-ss", f"{start_s:.1f}", "-t", f"{length_s:.1f}",
                          "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True)
    for line in out.stderr.splitlines():
        if "mean_volume:" in line:
            try:
                return float(line.split("mean_volume:")[1].split("dB")[0])
            except ValueError:
                pass
    return -91.0


def check_video(path: Path, expected_s: float, s, images: list[Path],
                strict_length_bounds: bool = True) -> tuple[bool, list[str]]:
    """Sanity checks before upload. Returns (ok, reasons)."""
    from PIL import Image, ImageStat
    reasons = []
    info = probe(path)
    if abs(info["duration"] - expected_s) > 5:
        reasons.append(f"duration {info['duration']:.0f}s differs from planned {expected_s:.0f}s")
    if strict_length_bounds and not (s.min_minutes * 60 - 5 <= info["duration"] <= s.max_minutes * 60 + 5):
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
    valid_imgs = [p for p in images if Path(p).exists()]
    dark = [p.name for p in valid_imgs if ImageStat.Stat(Image.open(p).convert("L")).mean[0] < 6]
    if dark and len(dark) * 2 > len(valid_imgs):
        reasons.append(f"{len(dark)} of {len(valid_imgs)} scene(s) are almost completely black")
    elif dark:
        logger.info(f"Quality check: {len(dark)} of {len(valid_imgs)} scene(s) are very dark (allowed)")
    return (not reasons), reasons


# ── bitrate-capped single-pass scene loop builder ──────────────────────────────

def _encode_args(s, tune: str = "film", rate_factor: float = 1.0) -> list[str]:
    crf = s.video_crf if hasattr(s, "video_crf") else min(s.crf, 21)
    preset = "medium" if s.height <= 1440 else "faster"
    maxrate = getattr(s, "effective_maxrate_mbps", 10.0) * rate_factor
    return [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-tune", tune,
        "-maxrate", f"{maxrate:.1f}M", "-bufsize", f"{maxrate * 2:.1f}M",
        "-g", str(s.fps * 4), "-bf", "2", "-profile:v", "high",
        "-pix_fmt", "yuv420p", "-r", str(s.fps), "-movflags", "+faststart",
    ]


def build_ambient_room_loop(hero_clip: Path, dest: Path, s) -> float:
    """
    Ambient Renders / Nomadic Ambience mode: single immersive continuous scene
    encoded once with calm-motion bitrate capping so 8-10h 4K stays compact (~4-8 GB).
    """
    from assemble import _ffmpeg
    if not dest.exists():
        _ffmpeg(
            "-i", str(hero_clip), "-an",
            "-vf", f"scale={s.width}:{s.height}:flags=lanczos,fps={s.fps},format=yuv420p",
            *_encode_args(s, tune="stillimage", rate_factor=0.65),
            str(dest),
        )
    # The real length of the cycle: callers loop it by this number, so it must match the file.
    dur = float(probe(dest).get("duration") or probe(hero_clip).get("duration") or 0.0)
    if dur <= 0:
        raise RuntimeError(f"could not read the length of {dest.name}")
    return dur


def _feed(src: Path, start: float, dur: float) -> list[str]:
    """FFmpeg input arguments: *dur* seconds of a loop file, starting *start* seconds in."""
    return ["-stream_loop", "-1", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(src)]


def _xfade_chain(count: int, lengths: list[float], xfade_s: float, labels: list[str]) -> tuple[list[str], float]:
    """Filter graph lines that cross-fade `labels[0] .. labels[count - 1]` one into the next.
    Returns (lines, total length)."""
    chain, prev, length = [], f"[{labels[0]}]", lengths[0]
    for i in range(1, count):
        xf = min(xfade_s, length / 3.0, lengths[i] / 3.0)
        chain.append(f"{prev}[{labels[i]}]xfade=transition=fade:duration={xf:.3f}:offset={length - xf:.3f}[x{i}]")
        prev = f"[x{i}]"
        length += lengths[i] - xf
    chain.append(f"{prev}format=yuv420p[v]")
    return chain, length


def _xfade_from_loops(plan: list[tuple[Path, float, float]], dest: Path, s, xfade_s: float) -> float:
    """Cross-fade (trimmed) loop files into *dest* with one FFmpeg graph: no files in between."""
    from assemble import _ffmpeg
    inputs: list[str] = []
    labels: list[str] = []
    for i, (src, start, dur) in enumerate(plan):
        inputs += _feed(src, start, dur)
        labels.append(f"s{i}")
    prep = ";".join(
        f"[{i}:v]scale={s.width}:{s.height}:flags=lanczos,fps={s.fps},format=yuv420p,setpts=PTS-STARTPTS[{lab}]"
        for i, lab in enumerate(labels))
    chain, length = _xfade_chain(len(plan), [p[2] for p in plan], xfade_s, labels)
    _ffmpeg(*inputs, "-filter_complex", prep + ";" + ";".join(chain), "-map", "[v]",
            *_encode_args(s, tune="film"), str(dest))
    return length


def _xfade_chunk(segs: list[tuple[Path, float]], dest: Path, s, xfade_s: float) -> float:
    """Cross-fade a small batch of finished files in one FFmpeg filter graph."""
    from assemble import _ffmpeg
    inputs: list[str] = []
    for seg, _ in segs:
        inputs += ["-i", str(seg)]
    chain, length = _xfade_chain(len(segs), [d for _, d in segs], xfade_s, [f"{i}:v" for i in range(len(segs))])
    _ffmpeg(*inputs, "-filter_complex", ";".join(chain), "-map", "[v]",
            *_encode_args(s, tune="film"), str(dest))
    return length


def _free_memory_gb() -> float:
    try:
        import psutil
        return psutil.virtual_memory().available / 2 ** 30
    except Exception:
        return 0.0


def _per_input_gb(s) -> float:
    """Memory one open input of the cross-fade graph holds (measured: 120 MB per 4K clip)."""
    return 0.2 * max(1, s.width * s.height) / (3840 * 2160)


def _graph_memory_gb(inputs: int, s) -> float:
    """Free memory needed to build the whole cross-fade graph in one go."""
    return _per_input_gb(s) * inputs + 1.5


def build_scene_loop(scene_clips: list[tuple[Path, float]], dest: Path, work: Path, s,
                     xfade_s: float = 6.0, format_style: str = "deep_sleep_music") -> float:
    """
    Cross-fade rendered scene clips into ONE seamless visual cycle with bitrate caps.
    - Single clip (ambient_room): optimizes that single hero loop directly (no self-jump).
    - Several clips: one FFmpeg graph straight from the loop files, so every second of the film is
      encoded once (encoded once more per generation before). Every open 4K input holds about
      200 MB incl. its share of the encoder; when little memory is free the same graph is built in
      batches that are joined afterwards (each second encoded twice, as before at most).
    """
    if not scene_clips:
        raise ValueError("no scene clips to loop")
    if len(scene_clips) == 1 or format_style == "ambient_room":
        return build_ambient_room_loop(scene_clips[0][0], dest, s)

    xfade_s = 4.0 if format_style == "scenic_film" else xfade_s
    first = scene_clips[0][0]
    plan = ([(first, xfade_s, scene_clips[0][1])] + [(p, 0.0, d) for p, d in scene_clips[1:]]
            + [(first, 0.0, xfade_s)])

    if _free_memory_gb() >= _graph_memory_gb(len(plan), s):
        return _xfade_from_loops(plan, dest, s, xfade_s)

    import shutil
    seg_dir = work / "cycle"
    shutil.rmtree(seg_dir, ignore_errors=True)   # parts written by an older version are not used any more
    seg_dir.mkdir(parents=True, exist_ok=True)
    n = len(plan)
    per_input_gb = _per_input_gb(s)
    batch = 8 if _free_memory_gb() >= per_input_gb * 9 + 1.0 else 5
    starts = list(range(0, n, batch))
    if len(starts) > 1 and n - starts[-1] == 1:      # never leave a batch with a single clip
        starts.pop()
    bounds = starts + [n]
    chunks: list[tuple[Path, float]] = []
    for k, start in enumerate(starts):
        chunk_out = seg_dir / f"chunk_{k:02d}.mp4"
        chunks.append((chunk_out, _xfade_from_loops(plan[start:bounds[k + 1]], chunk_out, s, xfade_s)))
    if len(chunks) == 1:
        chunks[0][0].replace(dest)
        shutil.rmtree(seg_dir, ignore_errors=True)
        return chunks[0][1]
    length = _xfade_chunk(chunks, dest, s, xfade_s)
    shutil.rmtree(seg_dir, ignore_errors=True)
    return length


def _escape_ass_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg's libass filter on Windows and POSIX."""
    p = path.resolve().as_posix()
    return p.replace(":", "\\:").replace("'", "\\'")


def mux_loop(loop: Path, soundtrack: Path, duration_s: float, dest: Path,
             s=None, sleep_dim_minutes: int = 0, black_screen_after: int = 0,
             subtitles_ass: Path | None = None) -> Path:
    """
    Repeat the visual cycle under the soundtrack for the full length.
    - Plain loop: instant stream copy (-c copy, zero re-encode).
    - Subtitles (Quran mode): burns styled ASS Arabic/English subtitles.
    - Sleep dimming / black screen: renders the smooth dim/fade intro once, then
      stream-concats a tiny dark/black loop for the remaining hours.
    """
    from assemble import _ffmpeg

    if subtitles_ass and subtitles_ass.exists():
        ass_esc = _escape_ass_path(subtitles_ass)
        enc = (_encode_args(s, tune="film") if s is not None else
               ["-c:v", "libx264", "-preset", "faster", "-crf", "20", "-maxrate", "6M", "-bufsize", "12M",
                "-pix_fmt", "yuv420p"])
        _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-i", str(soundtrack),
                "-map", "0:v", "-map", "1:a",
                "-vf", f"ass='{ass_esc}'",
                *enc, "-c:a", "copy", "-t", f"{duration_s:.3f}", "-movflags", "+faststart", str(dest))
        return dest

    dim_s = min(duration_s * 0.8, max(0.0, float(sleep_dim_minutes) * 60.0))
    black_s = min(duration_s * 0.85, max(0.0, float(black_screen_after) * 60.0))

    if (black_s > 30.0 or dim_s > 30.0) and s is not None:
        work = dest.parent / "work"
        work.mkdir(parents=True, exist_ok=True)
        enc = _encode_args(s, tune="stillimage", rate_factor=0.6)
        if black_s > 30.0:
            # Play normally, then smoothly fade to black over the last 60s of black_s, then hold pure black
            fade_d = min(60.0, black_s * 0.25)
            intro = work / "dim_intro.mp4"
            dark = work / "black_tail.mp4"
            _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-t", f"{black_s:.3f}", "-an",
                    "-vf", f"fade=t=out:st={black_s - fade_d:.2f}:d={fade_d:.2f},format=yuv420p",
                    *enc, str(intro))
            tail_s = max(1.0, duration_s - black_s)
            _ffmpeg("-f", "lavfi", "-i", f"color=c=black:s={s.width}x{s.height}:r={s.fps}",
                    "-t", f"{min(60.0, tail_s):.3f}", "-an", *enc, str(dark))
            concat = work / "black_concat.txt"
            reps = max(1, math.ceil(tail_s / 60.0))
            lines = [f"file '{intro.resolve().as_posix()}'\n"] + [f"file '{dark.resolve().as_posix()}'\n"] * reps
            concat.write_text("".join(lines), encoding="utf-8")
            _ffmpeg("-f", "concat", "-safe", "0", "-i", str(concat), "-i", str(soundtrack),
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "copy",
                    "-t", f"{duration_s:.3f}", "-movflags", "+faststart", str(dest))
            return dest
        else:
            # Gentle sleep dim: keep cozy 35% brightness after dim_s
            intro = work / "dim_intro.mp4"
            dark_loop = work / "dim_tail.mp4"
            fade_d = min(90.0, dim_s * 0.3)
            _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-t", f"{dim_s:.3f}", "-an",
                    "-vf", f"eq=brightness='-0.28*min(1,max(0,(t-{dim_s - fade_d:.2f})/{fade_d:.2f}))':eval=frame,format=yuv420p",
                    *enc, str(intro))
            _ffmpeg("-i", str(loop), "-an",
                    "-vf", "eq=brightness=-0.28:contrast=0.92,format=yuv420p",
                    *enc, str(dark_loop))
            tail_s = max(1.0, duration_s - dim_s)
            l_dur = max(1.0, float(probe(dark_loop).get("duration") or 30.0))
            reps = max(1, math.ceil(tail_s / l_dur))
            concat = work / "dim_concat.txt"
            lines = [f"file '{intro.resolve().as_posix()}'\n"] + [f"file '{dark_loop.resolve().as_posix()}'\n"] * reps
            concat.write_text("".join(lines), encoding="utf-8")
            _ffmpeg("-f", "concat", "-safe", "0", "-i", str(concat), "-i", str(soundtrack),
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "copy",
                    "-t", f"{duration_s:.3f}", "-movflags", "+faststart", str(dest))
            return dest

    _ffmpeg("-stream_loop", "-1", "-i", str(loop), "-i", str(soundtrack), "-map", "0:v", "-map", "1:a",
            "-c", "copy", "-t", f"{duration_s:.3f}", "-movflags", "+faststart", str(dest))
    return dest


def render_short(hero_video: Path, soundtrack: Path, dest: Path,
                 short_seconds: float = 45.0, start_offset_s: float = 15.0) -> Path:
    """
    Auto-cut a 9:16 vertical YouTube Short (1080x1920) from the hero video + soundtrack
    to drive discovery back to the long-form video.
    """
    from assemble import _ffmpeg
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dur = min(58.0, max(15.0, float(short_seconds)))
    vf = (
        "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
        "crop=1080:1920,fps=30,"
        f"fade=t=in:st=0:d=1.2,fade=t=out:st={dur - 1.5:.2f}:d=1.5,format=yuv420p"
    )
    af = f"afade=t=in:st=0:d=1.2,afade=t=out:st={dur - 1.5:.2f}:d=1.5"
    _ffmpeg(
        "-stream_loop", "-1", "-i", str(hero_video),
        "-ss", f"{max(0.0, start_offset_s):.2f}", "-i", str(soundtrack),
        "-map", "0:v", "-map", "1:a",
        "-t", f"{dur:.2f}", "-vf", vf, "-af", af,
        "-c:v", "libx264", "-preset", "faster", "-crf", "20", "-maxrate", "6M", "-bufsize", "12M",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(dest),
    )
    return dest
