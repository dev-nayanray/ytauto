"""
Turn a lesson (planner output) into a finished video.

Per segment: narration (and, for quizzes, the question) is spoken → slide
frames are drawn to cover the speech exactly (+ practice / quiz pauses) →
the frames and audio become one short clip. Clips are joined, then one final
pass burns in subtitles (exact word timing from the voice, Bangla shaped by
libass) and normalises loudness to -16 LUFS (YouTube's reference level).
Every step reuses its output when it exists, so a stopped run resumes.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from tutorial import slides
from tutorial import voice as tts

logger = logging.getLogger("tutorial.render")

PHOTO_URL = "https://api.pexels.com/v1/search"


def fetch_photo(query: str, dest: Path) -> Path | None:
    """One real, high-resolution landscape photo for *query* (Pexels, free to use)."""
    if not query:
        return None
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    key = os.environ.get("PEXELS_API_KEY", "")
    try:
        from config import is_placeholder
        if not key or is_placeholder(key):
            return None
    except Exception:
        pass
    import requests
    try:
        r = requests.get(PHOTO_URL, headers={"Authorization": key}, timeout=20,
                         params={"query": query, "orientation": "landscape", "size": "large", "per_page": 6})
        photos = [p for p in (r.json().get("photos") or []) if (p.get("width") or 0) >= 1600] if r.ok else []
        if not photos:
            return None
        src = photos[0]["src"].get("large2x") or photos[0]["src"].get("original")
        img = requests.get(src, timeout=60)
        img.raise_for_status()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(img.content)
        return dest
    except Exception as exc:
        logger.info(f"photo for '{query}' unavailable: {type(exc).__name__}")
        return None


def _quiz_question_text(seg: dict, lang: str) -> str:
    opts = seg.get("quiz_options") or []
    letters = "ABCD"
    if lang == "bn":
        return f"{seg.get('quiz_question')} " + " ".join(f"{letters[i]}: {o}।" for i, o in enumerate(opts)) + \
               " একটু ভাবুন।"
    return f"{seg.get('quiz_question')} " + " ".join(f"{letters[i]}: {o}." for i, o in enumerate(opts)) + \
           " Think about it."


def _write_concat(frames: list[tuple[Path, float]], dest: Path) -> None:
    lines = []
    for p, sec in frames:
        lines.append(f"file '{p.resolve().as_posix()}'")
        lines.append(f"duration {sec:.3f}")
    lines.append(f"file '{frames[-1][0].resolve().as_posix()}'")        # concat demuxer needs the last again
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _ass_time(t: float) -> str:
    h, rem = divmod(max(0.0, t), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def write_ass(captions: list[tuple[float, float, str]], dest: Path, s, lang: str) -> Path:
    font = "Nirmala UI" if lang == "bn" else "Segoe UI Semibold"
    size = int(46 * s.height / 1080)
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {s.width}\nPlayResY: {s.height}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H99000000,0,0,0,0,100,100,0,0,3,"
        f"{max(4, size // 6)},0,2,{int(s.width * 0.08)},{int(s.width * 0.08)},{int(s.height * 0.035)},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    body = "".join(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,"
                   f"{txt.replace(chr(10), ' ').replace('{', '(').replace('}', ')')}\n" for a, b, txt in captions)
    dest.write_text(header + body, encoding="utf-8")
    return dest


def _ass_filter_path(p: Path) -> str:
    # FFmpeg filter syntax: escape the drive colon and backslashes on Windows
    return p.resolve().as_posix().replace(":", "\\:")


def render_lesson(lesson: dict, work: Path, dest: Path, s, progress=None, check_stop=None) -> dict:
    """Render *lesson* into *dest*. Returns {"duration", "captions", "photos"}."""
    from assemble import _ffmpeg
    lang = lesson.get("language") or s.language
    vname = s.voice(lang)
    theme = slides.Theme(s.width, s.height, lang, s.accent_color, s.brand_name)
    segs = lesson["segments"]
    total = len(segs)
    work.mkdir(parents=True, exist_ok=True)
    clips, captions, t_offset, photos = [], [], 0.0, {}
    for i, seg in enumerate(segs):
        if check_stop:
            check_stop(f"at segment {i + 1}/{total}")
        sdir = work / f"seg_{i:02d}"
        sdir.mkdir(exist_ok=True)
        # 1. voice
        parts, lead = [], 0.0
        if seg["kind"] == "quiz":
            q = tts.synthesize(_quiz_question_text(seg, lang), sdir / "question.mp3", vname, s.speaking_rate)
            parts.append(q.path)
            captions += tts.caption_chunks(q.words, t_offset)
            lead = q.duration
        pause = 3.0 if seg["kind"] == "quiz" else (s.practice_pause_s if seg["kind"] == "practice" else 0.0)
        if seg["kind"] == "quiz":
            parts.append(tts.silence(sdir / "pause.mp3", pause))
        sp = tts.synthesize(seg["narration"], sdir / "speech.mp3", vname, s.speaking_rate)
        parts.append(sp.path)
        captions += tts.caption_chunks(sp.words, t_offset + lead + (pause if seg["kind"] == "quiz" else 0.0))
        if seg["kind"] == "practice":
            parts.append(tts.silence(sdir / "pause.mp3", pause))
        tail = 0.35                                     # small breath between segments
        parts.append(tts.silence(sdir / "tail.mp3", tail))
        seg_audio = sdir / "audio.m4a"
        if not seg_audio.exists():
            lst = sdir / "audio.txt"
            lst.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
            _ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-ar", "48000", "-ac", "2", "-c:a", "aac",
                    "-b:a", "192k", str(seg_audio))
        seg_dur = tts.probe_duration(seg_audio)
        # 2. slide frames covering the audio exactly
        photo = fetch_photo(seg.get("image_query", ""), work / "photos" / f"{i:02d}.jpg") \
            if seg["kind"] in ("intro", "concept", "tip") else None
        if photo:
            photos[i] = photo
        if seg["kind"] == "quiz":
            durs = {"lead": lead, "speech": max(0.5, seg_dur - lead - pause), "pause": pause}
        elif seg["kind"] == "practice":
            durs = {"lead": 0.0, "speech": max(0.5, seg_dur - pause), "pause": pause}
        else:
            durs = {"lead": 0.0, "speech": seg_dur, "pause": 0.0}
        clip = sdir / "clip.mp4"
        if not clip.exists():
            frames = slides.render_segment(seg, theme, i, total, sdir / "frames", photo, durs)
            _write_concat(frames, sdir / "frames.txt")
            _ffmpeg("-f", "concat", "-safe", "0", "-i", str(sdir / "frames.txt"), "-i", str(seg_audio),
                    "-vf", f"scale={s.width}:{s.height},fps={s.fps},format=yuv420p",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-tune", "stillimage",
                    "-c:a", "copy", "-t", f"{seg_dur:.3f}", "-movflags", "+faststart", str(clip))
        clips.append(clip)
        t_offset += seg_dur
        if progress:
            progress(i + 1, total)
    # 3. join + subtitles + loudness
    joined = work / "joined.mp4"
    if not joined.exists():
        lst = work / "clips.txt"
        lst.write_text("".join(f"file '{c.resolve().as_posix()}'\n" for c in clips), encoding="utf-8")
        _ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined))
    ass = write_ass(captions, work / "captions.ass", s, lang)
    if not dest.exists():
        # "ass" filter with complex shaping (HarfBuzz): Bangla vowel signs and conjuncts render correctly
        _ffmpeg("-i", str(joined), "-vf", f"ass='{_ass_filter_path(ass)}':shaping=complex",
                "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", str(dest))
    return {"duration": tts.probe_duration(dest), "captions": captions, "photos": photos}


def chapters(lesson: dict, work: Path) -> list[tuple[float, str]]:
    """YouTube chapters from the segment timings (headings of the main segments)."""
    out, t = [], 0.0
    for i, seg in enumerate(lesson["segments"]):
        a = work / f"seg_{i:02d}" / "audio.m4a"
        if seg["kind"] in ("intro", "concept", "code", "steps", "quiz", "recap") and seg.get("heading"):
            if not out or t - out[-1][0] >= 12:
                out.append((t, seg["heading"]))
        t += tts.probe_duration(a) if a.exists() else 0.0
    if out:
        out[0] = (0.0, out[0][1])
    return out if len(out) >= 3 else []
