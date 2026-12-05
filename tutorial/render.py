"""
Turn a lesson (planner output) into a finished video.

Classic style — per segment: narration (and, for quizzes, the question) is spoken →
slide frames are drawn to cover the speech exactly (+ practice / quiz pauses) →
the frames and audio become one short clip.

Role-play style — the Mentor and the Learner speak with two voices. Every turn is
its own voice file, so the mouth of the character on screen follows the loudness
of that turn, the other character reacts to what is said, and the subtitles are
coloured per speaker. The voices are joined as raw samples (not as MP3 frames), so
the timing stays exact over a whole lesson. The slide content is kept to the left
of the two characters.

Clips are joined, then one final pass burns in subtitles (exact word timing from
the voice, Bangla shaped by libass) and normalises loudness to -16 LUFS
(YouTube's reference level). Every step reuses its output when it exists, so a
stopped run resumes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path

from PIL import Image

from tutorial import characters
from tutorial import slides
from tutorial import voice as tts

logger = logging.getLogger("tutorial.render")

PHOTO_URL = "https://api.pexels.com/v1/search"
ANIM_FPS = 15                 # the characters (mouth, blinks) are animated at 15 frames per second
GAP_SWITCH = 0.45             # silence before the other character starts talking
GAP_SAME = 0.22               # silence between two turns of the same character
QUIZ_PAUSE = 3.0              # time for the viewer to think before the answer is shown
TAIL = 0.35                   # a short breath at the end of every segment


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


def _ass_colour(rgb) -> str:
    return "&H00%02X%02X%02X" % (rgb[2], rgb[1], rgb[0])           # ASS colours are &HAABBGGRR


def _ass_text(txt: str) -> str:
    return txt.replace("\n", " ").replace("{", "(").replace("}", ")")


def write_ass(captions: list[tuple], dest: Path, s, lang: str, speakers: dict | None = None,
              text_right: int | None = None) -> Path:
    """
    Subtitles for the whole video. *speakers* ({"mentor": {"name", "colour"}, "learner": {...}}) turns
    on the role-play subtitles: one style per character, the name in front of every line. *text_right*
    keeps the lines inside the content area, left of the characters.
    """
    font = "Nirmala UI" if lang == "bn" else "Segoe UI Semibold"
    size = int(46 * s.height / 1080)
    margin_l, margin_r = int(s.width * 0.08), int(s.width * 0.08)
    if text_right:                                    # centred in the area left of the characters
        margin_l = int(s.width * 0.035)
        margin_r = max(margin_l, s.width - text_right + int(s.width * 0.035))

    def style(name: str, colour: str) -> str:
        return (f"Style: {name},{font},{size},{colour},&H00FFFFFF,&H00000000,&H99000000,0,0,0,0,100,100,0,0,3,"
                f"{max(4, size // 6)},0,2,{margin_l},{margin_r},{int(s.height * 0.035)},1\n")

    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {s.width}\nPlayResY: {s.height}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        + style("Default", "&H00FFFFFF")
        + (style("Mentor", _ass_colour(speakers["mentor"]["colour"]))
           + style("Learner", _ass_colour(speakers["learner"]["colour"])) if speakers else "")
        + "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    body = ""
    for cap in captions:
        a, b, txt = cap[0], cap[1], cap[2]
        if len(cap) > 3 and speakers and cap[3] in speakers:        # (start, end, text, speaker)
            who = speakers[cap[3]]
            body += (f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},{cap[3].capitalize()},,0,0,0,,"
                     f"{{\\b1}}{_ass_text(who['name'])}:{{\\b0}} {_ass_text(txt)}\n")
        else:
            body += f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,{_ass_text(txt)}\n"
    dest.write_text(header + body, encoding="utf-8")
    return dest


def _ass_filter_path(p: Path) -> str:
    # FFmpeg filter syntax: escape the drive colon and backslashes on Windows
    return p.resolve().as_posix().replace(":", "\\:")


def render_lesson(lesson: dict, work: Path, dest: Path, s, progress=None, check_stop=None) -> dict:
    """Render *lesson* into *dest*. Returns {"duration", "captions", "photos", "video_style"}."""
    # the lesson follows the style it was planned in (its script depends on it)
    style = lesson.get("video_style") or getattr(s, "video_style", "slides")
    if style == "roleplay":
        return _render_roleplay(lesson, work, dest, s, progress, check_stop)
    return _render_slides(lesson, work, dest, s, progress, check_stop)


# ── classic style: one narrator ────────────────────────────────────────────────

def _render_slides(lesson: dict, work: Path, dest: Path, s, progress=None, check_stop=None) -> dict:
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
            question = _quiz_question_text(seg, lang)
            q = tts.synthesize(question, sdir / "question.mp3", vname, s.speaking_rate)
            parts.append(q.path)
            captions += tts.caption_chunks(tts.with_punctuation(question, q.words), t_offset)
            lead = q.duration
        pause = QUIZ_PAUSE if seg["kind"] == "quiz" else (s.practice_pause_s if seg["kind"] == "practice" else 0.0)
        if seg["kind"] == "quiz":
            parts.append(tts.silence(sdir / "pause.mp3", pause))
        sp = tts.synthesize(seg["narration"], sdir / "speech.mp3", vname, s.speaking_rate)
        parts.append(sp.path)
        captions += tts.caption_chunks(tts.with_punctuation(seg["narration"], sp.words),
                                        t_offset + lead + (pause if seg["kind"] == "quiz" else 0.0))
        if seg["kind"] == "practice":
            parts.append(tts.silence(sdir / "pause.mp3", pause))
        parts.append(tts.silence(sdir / "tail.mp3", TAIL))                # small breath between segments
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
    return {"duration": tts.probe_duration(dest), "captions": captions, "photos": photos, "video_style": "slides"}


# ── role-play style: the Mentor and the Learner talk ───────────────────────────

def _tag(*vals) -> str:
    """Short fingerprint: voice files are cached under it, so a changed voice, pace or text is re-spoken."""
    return hashlib.sha1("|".join(str(v) for v in vals).encode("utf-8")).hexdigest()[:8]


def _dialogue(seg: dict, kind: str) -> list[dict]:
    """The spoken turns of a segment. A segment without dialogue is one turn of the Mentor."""
    turns = [t for t in (seg.get("dialogue") or [])
             if isinstance(t, dict) and t.get("speaker") in ("mentor", "learner") and str(t.get("text") or "").strip()]
    if not turns and str(seg.get("narration") or "").strip():
        turns = [{"speaker": "mentor", "emotion": characters.MENTOR_MOOD.get(kind, "explaining"),
                  "text": seg["narration"]}]
    for t in turns:
        if t.get("emotion") not in characters.EMOTIONS:
            t["emotion"] = "explaining" if t["speaker"] == "mentor" else "curious"
    return turns


def _voice_keys(s, voices: dict[str, str]) -> dict[str, str]:
    """Fingerprint of everything that decides how a character sounds."""
    out = {}
    for role in ("mentor", "learner"):
        out[role] = _tag(voices[role], getattr(s, "voice_provider", "edge"),
                         s.speaking_rate if role == "mentor" else getattr(s, "learner_speaking_rate", "+0%"),
                         getattr(s, "mentor_pitch", "+0Hz") if role == "mentor" else getattr(s, "learner_pitch", "+0Hz"),
                         (getattr(s, "elevenlabs_mentor_voice", "") if role == "mentor"
                          else getattr(s, "elevenlabs_learner_voice", "")),
                         getattr(s, "elevenlabs_model", "elevenlabs_multilingual_v2"))
    return out


def _segment_audio(seg: dict, kind: str, sdir: Path, s, voices: dict[str, str], lang: str, t_offset: float) -> dict:
    """
    Speak one segment: the quiz question, then the dialogue turns with natural pauses between them,
    the practice pause and a short tail. Returns the timeline of the segment:
    {"seconds", "lead", "pause", "turns": [{role, emotion, start, end, mouths}], "captions", "audio", "pcm"}.
    """
    vkey = _voice_keys(s, voices)
    sdir.mkdir(parents=True, exist_ok=True)
    parts, turns, captions = [], [], []
    lead = pause = 0.0

    def speak(text: str, name: str, role: str, emotion: str, start: float) -> float:
        sp = tts.speak_turn(text, sdir / f"{name}_{_tag(text, vkey[role], emotion)}.mp3", role, s, voices, emotion)
        pcm, seconds = tts.wav_twin(sp.path)               # the real length, known only after decoding
        parts.append(pcm)
        turns.append({"role": role, "emotion": emotion, "start": start, "end": start + seconds,
                      "mouths": tts.visemes(sp.path, ANIM_FPS)})
        captions.extend(tts.caption_chunks(tts.with_punctuation(text, sp.words), t_offset + start, speaker=role,
                                           until=t_offset + start + seconds))
        return seconds

    def gap(name: str, seconds: float) -> float:
        pcm, real = tts.wav_twin(tts.silence(sdir / f"{name}_{int(round(seconds * 1000))}.wav", seconds))
        parts.append(pcm)
        return real

    # A quiz is a conversation too: the Mentor reads the question, the Learner says what they would answer
    # (the screen still shows the question), the viewer gets a pause to think — only then is the answer revealed.
    dialogue = _dialogue(seg, kind)
    guess = []
    if kind == "quiz":
        first_learner = next((k for k, t in enumerate(dialogue) if t["speaker"] == "learner"), -1)
        if first_learner >= 0:
            guess, dialogue = dialogue[:first_learner + 1], dialogue[first_learner + 1:]

    def converse(items: list[dict], cursor: float, previous: str | None) -> tuple[float, str | None]:
        """Speak turns in order, with a natural pause between them: (time after the last turn, last speaker)."""
        for turn in items:
            if previous is not None:
                cursor += gap(f"gap{len(turns):02d}", GAP_SWITCH if previous != turn["speaker"] else GAP_SAME)
            cursor += speak(turn["text"], f"turn{len(turns):02d}", turn["speaker"], turn["emotion"], cursor)
            previous = turn["speaker"]
        return cursor, previous

    cursor, previous = 0.0, None
    if kind == "quiz":
        cursor += speak(_quiz_question_text(seg, lang), "question", "mentor", "explaining", 0.0)
        cursor, previous = converse(guess, cursor, "mentor")
        lead = cursor                       # the question stays on screen until the pause ends
        pause = QUIZ_PAUSE
        cursor += gap("pause", QUIZ_PAUSE)
    # after the quiz pause nobody needs a second pause
    cursor, previous = converse(dialogue, cursor, None if kind == "quiz" else previous)
    if kind == "practice":
        pause = s.practice_pause_s
        cursor += gap("pause", pause)
    gap("tail", TAIL)
    audio, seconds = tts.studio_audio(parts, sdir / "audio.m4a", getattr(s, "voice_polish", True))
    return {"seconds": seconds, "lead": lead, "pause": pause, "turns": turns, "captions": captions,
            "audio": audio, "pcm": audio.with_name("voice.wav")}


def _render_stage_clip(frames: list[tuple[Path, float]], dest: Path, timeline: dict, stage, kind: str, s,
                       index: int) -> None:
    """
    Stream one segment to FFmpeg: every animation frame is the slide with both characters on it —
    the speaker's mouth follows the loudness of the voice, the listener reacts, both blink.
    """
    from config import FFMPEG_EXE
    fps = ANIM_FPS
    turns = timeline["turns"]
    idle = {role: characters.listener_emotion(role, kind, "neutral") for role in ("mentor", "learner")}
    n = int(round(timeline["seconds"] * fps))
    blinks = {role: characters.blink_frames(n, fps, seed=index * 7 + (3 if role == "learner" else 0))
              for role in ("mentor", "learner")}
    part = dest.with_name(f"{dest.stem}.part{dest.suffix}")
    cmd = [FFMPEG_EXE, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{s.width}x{s.height}",
           "-r", str(fps), "-i", "-", "-i", str(timeline["audio"]), "-vf", f"fps={s.fps},format=yuv420p",
           "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-tune", "stillimage", "-c:a", "copy",
           "-t", f"{timeline['seconds']:.3f}", "-movflags", "+faststart", str(part)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        f, covered = 0, 0.0
        for png, sec in frames:
            with Image.open(png) as im:
                base = im.convert("RGB")
            for _ in range(int(round((covered + sec) * fps)) - int(round(covered * fps))):
                t = f / fps
                speaker = next((c for c in turns if c["start"] <= t < c["end"]), None)
                if speaker is None:                           # a pause: both listen
                    emotions, mouths = idle, {"mentor": "closed", "learner": "closed"}
                else:
                    other = "learner" if speaker["role"] == "mentor" else "mentor"
                    k = int((t - speaker["start"]) * fps)
                    emotions = {speaker["role"]: speaker["emotion"],
                                other: characters.listener_emotion(other, kind, speaker["emotion"])}
                    mouths = {speaker["role"]: speaker["mouths"][k] if k < len(speaker["mouths"]) else "closed",
                              other: "closed"}
                blink_now = {role: blinks[role][f] if f < len(blinks[role]) else False for role in blinks}
                proc.stdin.write(stage.frame(base, speaker["role"] if speaker else None, emotions, mouths,
                                             blink_now).tobytes())
                f += 1
            covered += sec
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RuntimeError(f"FFmpeg failed while rendering segment {index + 1}:\n{err[-2000:]}")
    except BrokenPipeError:
        proc.kill()
        proc.wait()
        err = proc.stderr.read().decode("utf-8", "replace")
        part.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg stopped while rendering segment {index + 1}:\n{err[-2000:]}")
    except BaseException:
        proc.kill()
        proc.wait()
        part.unlink(missing_ok=True)
        raise
    os.replace(part, dest)


def _join_pcm(parts: list[Path], dest: Path) -> Path:
    """All voice tracks of the lesson end to end, as samples (the exact audio of the final video)."""
    import wave
    if dest.exists() and dest.stat().st_size > 44:
        return dest
    part = dest.with_name(f"{dest.stem}.part{dest.suffix}")     # complete, or not there at all
    with wave.open(str(part), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(tts.SAMPLE_RATE)
        for p in parts:
            with wave.open(str(p), "rb") as r:
                w.writeframes(r.readframes(r.getnframes()))
    os.replace(part, dest)
    return dest


def character_portraits(s) -> dict:
    """AI portraits per character when that style is selected; empty = the drawn characters are used."""
    if getattr(s, "character_style", "modern_human") != "ai_illustrated":
        return {}
    return {role: characters.get_ai_portrait(role, s) for role in ("mentor", "learner")}


def _render_roleplay(lesson: dict, work: Path, dest: Path, s, progress=None, check_stop=None) -> dict:
    from assemble import _ffmpeg
    from jsonio import atomic_write_json, read_json
    lang = lesson.get("language") or s.language
    voices = s.voices(lang)
    theme = slides.Theme(s.width, s.height, lang, s.accent_color, s.brand_name)
    portraits = character_portraits(s)
    stage = characters.RolePlayStage(theme, s.mentor_name, s.learner_name, portraits.get("mentor"),
                                     portraits.get("learner"))
    speakers = {"mentor": {"name": s.mentor_name, "colour": theme.accent},
                "learner": {"name": s.learner_name, "colour": characters.PROFILES["learner"]["rim"]}}
    look = _tag(s.width, s.height, s.fps, s.accent_color, s.brand_name, lang, s.mentor_name, s.learner_name,
                getattr(s, "character_style", "modern_human"))
    segs = lesson["segments"]
    total = len(segs)
    work.mkdir(parents=True, exist_ok=True)
    clips, captions, t_offset, pcm, n_turns = [], [], 0.0, [], 0
    for i, seg in enumerate(segs):
        if check_stop:
            check_stop(f"at segment {i + 1}/{total}")
        sdir = work / f"seg_{i:02d}"
        sdir.mkdir(exist_ok=True)
        # 1. the voices of this segment, with the timeline of who talks when
        tl = _segment_audio(seg, seg["kind"], sdir, s, voices, lang, t_offset)
        captions += tl["captions"]
        pcm.append(tl["pcm"])
        n_turns += len(tl["turns"])
        # 2. the slide with both characters animated over it
        clip = sdir / "clip.mp4"
        fingerprint = _tag(look, tl["seconds"], tl["lead"], tl["pause"],
                           [(c["role"], c["emotion"], round(c["start"], 3), round(c["end"], 3)) for c in tl["turns"]])
        if not clip.exists() or (read_json(sdir / "clip.json", default=None) or {}).get("fingerprint") != fingerprint:
            durs = {"lead": tl["lead"], "speech": max(0.5, tl["seconds"] - tl["lead"] - tl["pause"]),
                    "pause": tl["pause"]}
            frames = slides.render_segment(seg, theme, i, total, sdir / "frames", None, durs)
            _render_stage_clip(frames, clip, tl, stage, seg["kind"], s, i)
            atomic_write_json(sdir / "clip.json", {"fingerprint": fingerprint})
        clips.append(clip)
        t_offset += tl["seconds"]
        if progress:
            progress(i + 1, total)
    # 3. join the clips, then one pass with the subtitles and loudness over the complete voice track
    joined = work / "joined.mp4"
    if not joined.exists():
        lst = work / "clips.txt"
        lst.write_text("".join(f"file '{c.resolve().as_posix()}'\n" for c in clips), encoding="utf-8")
        _ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined))
    ass = write_ass(captions, work / "captions.ass", s, lang, speakers=speakers, text_right=theme.right)
    full = _join_pcm(pcm, work / "voice_full.wav")
    if not dest.exists():
        _ffmpeg("-i", str(joined), "-i", str(full), "-map", "0:v:0", "-map", "1:a:0",
                "-vf", f"ass='{_ass_filter_path(ass)}':shaping=complex",
                "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest",
                "-movflags", "+faststart", str(dest))
    return {"duration": tts.probe_duration(dest), "captions": captions, "photos": {}, "video_style": "roleplay",
            "speakers": {r: speakers[r]["name"] for r in speakers}, "turns": n_turns}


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
