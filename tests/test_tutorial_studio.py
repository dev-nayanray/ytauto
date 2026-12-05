"""Tutorial Studio: lesson cleaning, subtitles, slides (EN + Bangla) and a full render with a fake voice."""
import json
from pathlib import Path

import pytest
from PIL import Image

from tutorial import planner, render, settings as ts, slides
from tutorial import voice as tts


def _raw_segment(kind, **kw):
    base = {"kind": kind, "heading": "Heading", "narration": "This is a clear narration for the viewer.",
            "bullets": [], "code_language": "text", "code_filename": "", "code": "", "highlight_lines": [],
            "image_query": "", "quiz_question": "", "quiz_options": [], "quiz_answer": 0}
    base.update(kw)
    return base


def test_clean_lesson_validates_and_clamps():
    data = {"topic": "PHP", "title": "PHP basics", "level": "expert??", "summary": "",
            "segments": [_raw_segment("intro"),
                         _raw_segment("code", code="<?php\necho 'hi';", code_language="php", highlight_lines=[2, 99]),
                         _raw_segment("code", code=""),                       # empty code → concept
                         _raw_segment("quiz", quiz_question="Q?", quiz_options=["a", "b"], quiz_answer=7),
                         _raw_segment("recap", narration="ok")],             # too short → dropped
            "thumbnail_text": "PHP", "thumbnail_sub": "", "thumbnail_badge": "beginner",
            "seo_title": "", "seo_description": "d", "seo_tags": ["php"]}
    lesson = planner.clean_lesson(data, "en")
    kinds = [s["kind"] for s in lesson["segments"]]
    assert kinds == ["intro", "code", "concept", "quiz"]
    assert lesson["level"] == "beginner" and lesson["segments"][1]["highlight_lines"] == [2]
    assert lesson["segments"][3]["quiz_answer"] == 0 and lesson["thumbnail_badge"] == "BEGINNER"
    assert lesson["seo"]["title"] == "PHP basics"


def test_caption_chunks_follow_word_timing():
    words = [(0.0, 0.3, "Hello"), (0.3, 0.6, "world."), (0.7, 1.0, "This"), (1.0, 1.2, "is"), (1.2, 1.5, "PHP.")]
    caps = tts.caption_chunks(words, offset=10.0)
    assert caps[0][2] == "Hello world." and caps[0][0] == 10.0
    assert caps[1][2] == "This is PHP." and caps[1][0] == pytest.approx(10.7)
    assert all(b > a for a, b, _ in caps)


@pytest.mark.parametrize("lang", ["en", "bn"])
def test_every_slide_kind_renders(tmp_path, lang):
    t = slides.Theme(1280, 720, lang, "#f59e0b", "Code Creativity Bd")
    photo = tmp_path / "p.jpg"
    Image.new("RGB", (1800, 1200), (90, 120, 160)).save(photo)
    lesson = planner.local_lesson("HTML basics", lang)
    segs = lesson["segments"] + [
        dict(_raw_segment("quiz", quiz_question="Which tag?", quiz_options=["<p>", "<h1>", "<div>"], quiz_answer=1)),
        dict(_raw_segment("steps", bullets=["Open the file", "Add the code"])),
        dict(_raw_segment("outro")),
        dict(_raw_segment("code", code="\n".join(f"line {i}" for i in range(30)), code_language="text",
                          highlight_lines=[25])),
    ]
    for i, seg in enumerate(segs):
        frames = slides.render_segment(seg, t, i, len(segs), tmp_path / "f", photo,
                                       {"speech": 6.0, "pause": 3.0 if seg["kind"] in ("quiz", "practice") else 0,
                                        "lead": 2.0 if seg["kind"] == "quiz" else 0})
        total = sum(sec for _, sec in frames)
        expect = 6.0 + (3.0 if seg["kind"] in ("quiz", "practice") else 0) + (2.0 if seg["kind"] == "quiz" else 0)
        assert abs(total - expect) < 0.05, (seg["kind"], total)
        assert Image.open(frames[0][0]).size == (1280, 720)
    out = slides.render_thumbnail(lesson, t, photo, tmp_path / "thumb.jpg")
    assert Image.open(out).size == (1280, 720)


def test_long_code_never_gets_tiny():
    t = slides.Theme(1920, 1080, "en", "#f59e0b", "")
    size, rows = slides.code_window_rows(t, 200, 40)
    assert size >= slides.MIN_CODE_SIZE and rows < 40          # scrolls instead of shrinking


@pytest.mark.parametrize("style", ["slides", "roleplay"])
def test_full_render_with_a_fake_voice(tmp_path, monkeypatch, style):
    """Real ffmpeg render: segments → clip → joined video with burned subtitles and normalised audio."""
    def fake_synth(text, dest, voice, rate="+0%", attempts=4, **kw):
        tts.silence(dest, 1.5)
        words = [(0.1 + 0.2 * i, 0.3 + 0.2 * i, w) for i, w in enumerate(text.split()[:6])]
        return tts.Speech(dest, tts.probe_duration(dest), words, voice)
    monkeypatch.setattr(tts, "synthesize", fake_synth)
    monkeypatch.setattr(render, "fetch_photo", lambda q, dest: None)
    s = ts.TutorialSettings()
    s.resolution = "720p"
    lesson = planner.local_lesson("HTML basics", "bn")
    lesson["video_style"] = style
    info = render.render_lesson(lesson, tmp_path / "work", tmp_path / "video.mp4", s)
    assert info["video_style"] == style
    assert (tmp_path / "video.mp4").exists() and info["duration"] > 6
    assert info["captions"] and (tmp_path / "work" / "captions.ass").read_text(encoding="utf-8").count("Dialogue") > 0
    from meditation.render import probe
    p = probe(tmp_path / "video.mp4")
    assert (p["width"], p["height"]) == (1280, 720) and p["has_audio"]


def test_settings_validate_and_voices():
    s = ts.TutorialSettings()
    assert not s.validate() and s.voice("bn").startswith("bn-BD") and s.voice("en").startswith("en-US")
    assert s.video_style == "roleplay" and s.voices("bn") == {"mentor": "bn-BD-PradeepNeural",
                                                               "learner": "bn-BD-NabanitaNeural"}
    s.language = "xx"
    assert s.validate()
