"""Tutorial Studio role-play: dialogue, two voices, lip-sync, the character stage, a full render and the API."""
import asyncio
import io
import json
import math
import struct
import wave
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from tutorial import characters, pipeline, planner, render, settings as ts, slides
from tutorial import voice as tts


def _seg(kind, **kw):
    base = {"kind": kind, "heading": "Heading", "narration": "This is a clear narration for the viewer.",
            "bullets": [], "code_language": "text", "code_filename": "", "code": "", "highlight_lines": [],
            "image_query": "", "quiz_question": "", "quiz_options": [], "quiz_answer": 0}
    base.update(kw)
    return base


def _fake_voice(seconds: float, used: list | None = None):
    """A stand-in for the voice service: a tone of *seconds* (loud, so the mouths move) and made-up word timings."""
    def synth(text, dest, voice, rate="+0%", attempts=4, **kw):
        from assemble import _ffmpeg
        if used is not None:
            used.append(voice)
        _ffmpeg("-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}", "-ac", "1", "-c:a", "libmp3lame",
                "-b:a", "48k", str(dest))
        words = [(0.1 + 0.15 * i, 0.25 + 0.15 * i, w) for i, w in enumerate(text.split()[:5])]
        return tts.Speech(Path(dest), tts.probe_duration(dest), words, voice)
    return synth


# ── the script ─────────────────────────────────────────────────────────────────

def test_clean_lesson_keeps_a_validated_dialogue():
    talk = {"kind": "code", "heading": "Tags", "narration": "One short summary of the code.", "code": "<p>Hi</p>",
            "code_language": "html",
            "dialogue": [
                {"speaker": "mentor", "emotion": "happy", "text": "Look at **line** one."},
                {"speaker": "learner", "emotion": "suspicious", "text": "What is a `tag`?"},
                {"speaker": "robot", "emotion": "happy", "text": "I am not a character"},
                {"speaker": "learner", "emotion": "curious", "text": "   "},
                {"speaker": "mentor", "emotion": "explaining", "text": "Use the <div> tag."},
            ]}
    fillers = [_seg("concept", narration="A narration that is long enough to keep.")] * 3
    lesson = planner.clean_lesson({"topic": "HTML", "title": "Tags", "segments": [talk] + fillers}, "en", roleplay=True)
    turns = lesson["segments"][0]["dialogue"]
    assert [(t["speaker"], t["emotion"]) for t in turns] == [("mentor", "happy"), ("learner", "curious"),
                                                            ("mentor", "explaining")]
    assert turns[0]["text"] == "Look at line one." and turns[2]["text"] == "Use the div tag."
    assert lesson["video_style"] == "roleplay"
    classic = planner.clean_lesson({"topic": "HTML", "title": "Tags", "segments": [talk] + fillers}, "en")
    assert classic["video_style"] == "slides" and all(not s["dialogue"] for s in classic["segments"])


def test_a_segment_without_dialogue_is_one_turn_of_the_mentor():
    turns = render._dialogue({"narration": "Welcome to the lesson.", "dialogue": []}, "intro")
    assert [(t["speaker"], t["emotion"]) for t in turns] == [("mentor", "happy")]
    turns = render._dialogue({"narration": "", "dialogue": [
        {"speaker": "learner", "emotion": "unknown", "text": "Why?"},
        {"speaker": "mentor", "emotion": "happy", "text": "Because."},
        {"speaker": "ghost", "text": "boo"},
        {"speaker": "mentor", "text": "   "}]}, "code")
    assert [(t["speaker"], t["emotion"]) for t in turns] == [("learner", "curious"), ("mentor", "happy")]


def test_local_lesson_has_a_dialogue_in_both_languages():
    for lang in ("en", "bn"):
        lesson = planner.local_lesson("HTML basics", lang)
        for seg in lesson["segments"]:
            assert 2 <= len(seg["dialogue"]) <= 4 and seg["dialogue"][0]["speaker"] in ("mentor", "learner")
            assert all(t["emotion"] in characters.EMOTIONS for t in seg["dialogue"])


# ── voices ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang", ["en", "bn"])
@pytest.mark.parametrize("mentor", ["male", "female"])
@pytest.mark.parametrize("learner", ["male", "female"])
def test_the_two_characters_never_share_a_voice(lang, mentor, learner):
    s = ts.TutorialSettings()
    s.voice_gender, s.learner_voice_gender = mentor, learner
    v = s.voices(lang)
    assert v["mentor"] != v["learner"]
    assert all(x in tts.FALLBACKS[lang] and x.startswith(lang) for x in v.values())


def test_each_character_is_spoken_with_its_own_voice_and_pace(tmp_path, monkeypatch):
    seen = {}

    def synth(text, dest, voice, rate="+0%", attempts=4, pitch="+0Hz", provider="edge", emotion="neutral",
              voice_id="", model=""):
        seen[Path(dest).name] = (voice, rate, pitch, provider, emotion, voice_id)
        return tts.Speech(Path(dest), 1.0, [], voice)
    monkeypatch.setattr(tts, "synthesize", synth)
    s = ts.TutorialSettings()
    s.learner_speaking_rate, s.learner_pitch, s.voice_provider = "+6%", "+8Hz", "elevenlabs"
    v = s.voices()
    tts.speak_turn("Hello", tmp_path / "a.mp3", "mentor", s, v, "explaining")
    tts.speak_turn("Hi", tmp_path / "b.mp3", "learner", s, v, "curious")
    assert seen["a.mp3"] == (v["mentor"], s.speaking_rate, "+0Hz", "elevenlabs", "explaining", s.elevenlabs_mentor_voice)
    assert seen["b.mp3"] == (v["learner"], "+6%", "+8Hz", "elevenlabs", "curious", s.elevenlabs_learner_voice)


def test_voice_polish_is_a_light_filter():
    assert "highpass" in tts.polish_filters(True) and "acompressor" in tts.polish_filters(True)
    assert tts.polish_filters(False) == "anull"


# ── subtitles ──────────────────────────────────────────────────────────────────

def test_subtitles_get_the_punctuation_back_and_break_at_sentences():
    text = "Nice, I have wanted to learn this for a while. Welcome Maya! Today we will learn HTML basics, step by step, and build a real example together."
    words = [(0.3 * i, 0.3 * i + 0.25, w) for i, w in enumerate(text.replace(",", "").replace(".", "").replace("!", "").split())]
    restored = tts.with_punctuation(text, words)
    assert [w[2] for w in restored] == text.split() and restored[0][0] == 0.0
    assert tts.with_punctuation("One two three", words) == words            # not the same words: leave them
    lines = [c[2] for c in tts.caption_chunks(restored)]
    assert lines == ["Nice, I have wanted to learn this for a while.", "Welcome Maya!",
                     "Today we will learn HTML basics,", "step by step, and build a real example together."]


def test_a_characters_last_line_stops_when_the_character_stops():
    words = [(0.0, 0.3, "Hello"), (0.3, 0.6, "world."), (0.7, 1.0, "This"), (1.0, 1.2, "is"), (1.2, 1.5, "PHP.")]
    caps = tts.caption_chunks(words, offset=10.0, speaker="mentor", until=10.6)
    assert caps == [(10.0, 10.58, "Hello world.", "mentor")]
    free = tts.caption_chunks(words, offset=10.0)
    assert free[1] == (10.7, 11.5, "This is PHP.")                           # without a limit the line stays readable


# ── lip-sync ───────────────────────────────────────────────────────────────────

def _loud_quiet_wav(path: Path, seconds: int = 3, sr: int = 16000) -> Path:
    """Every second: half a second of a loud tone, then half a second of silence."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        for sec in range(seconds):
            w.writeframes(b"".join(struct.pack("<h", int(16000 * math.sin(2 * math.pi * 220 * n / sr)))
                                   for n in range(sr // 2)))
            w.writeframes(b"\x00\x00" * (sr // 2))
    return path


def test_mouths_follow_the_loudness_of_the_voice(tmp_path):
    shapes = tts.visemes(_loud_quiet_wav(tmp_path / "speech.wav"), fps=12)
    assert 35 <= len(shapes) <= 37
    for sec in range(3):
        assert shapes[sec * 12 + 3] in ("open", "wide")                      # in the middle of the loud part
        assert shapes[sec * 12 + 11] == "closed"                             # the mouth closes in the silence
    assert tts.visemes(tmp_path / "missing.wav", fps=12) == []


def test_blinks_are_short_and_irregular():
    n = 15 * 60
    a, b = characters.blink_frames(n, 15, seed=3), characters.blink_frames(n, 15, seed=4)

    def runs(flags):
        out, cur = [], 0
        for f in flags + [False]:
            if f:
                cur += 1
            elif cur:
                out.append(cur)
                cur = 0
        return out
    ra = runs(a)
    assert 11 <= len(ra) <= 28 and all(1 <= r <= 3 for r in ra)              # every 2-5 seconds, about 0.15 s
    assert a != b


def test_listener_reacts_to_the_speaker():
    assert characters.listener_emotion("learner", "code", "excited") == "happy"
    assert characters.listener_emotion("learner", "code", "explaining") == "thinking"
    assert characters.listener_emotion("mentor", "quiz", "neutral") == "thinking"
    assert characters.listener_emotion("learner", "no-such-kind", "neutral") == "curious"


# ── the stage ──────────────────────────────────────────────────────────────────

def test_stage_keeps_the_slide_content_clear_of_the_characters(tmp_path):
    t = slides.Theme(1920, 1080, "en", "#f59e0b", "Code Creativity Bd")
    stage = characters.RolePlayStage(t, "Rafi", "Maya")
    assert 0 < t.right < stage.x0 and stage.cw > 300 and stage.ch > 250
    assert stage.preview().size == (stage.cw * 2 + t.px(24), stage.ch)
    lesson = planner.local_lesson("HTML basics", "en")
    frames = slides.render_segment(lesson["segments"][1], t, 1, 4, tmp_path / "f", None,
                                   {"speech": 10.0, "pause": 0.0, "lead": 0.0})
    base = Image.open(frames[-1][0]).convert("RGB")
    out = stage.frame(base, "learner", {"mentor": "thinking", "learner": "confused"},
                      {"mentor": "closed", "learner": "wide"}, {"mentor": False, "learner": True})
    assert out.size == base.size
    left = (0, 0, t.right - t.px(40), t.h)
    assert ImageChops.difference(out.crop(left), base.crop(left)).getbbox() is None    # content untouched
    for role in ("mentor", "learner"):
        x, y = stage.pos[role]
        box = (x, y, x + stage.cw, y + stage.ch)
        assert ImageChops.difference(out.crop(box), base.crop(box)).getbbox() is not None
    # the same states are drawn once: a second frame is a pure copy of cached cards
    assert stage.frame(base, "learner", {"mentor": "thinking", "learner": "confused"},
                       {"mentor": "closed", "learner": "wide"}, {"mentor": False, "learner": True}).tobytes() \
        == out.tobytes()


def test_every_expression_and_mouth_can_be_drawn():
    sheet = Image.new("RGB", (characters.draw_character().size[0] * 2, 10), (0, 0, 0))
    assert sheet.size[0] > 0
    for role in ("mentor", "learner"):
        for emotion in characters.EMOTIONS:
            for mouth in characters.MOUTHS:
                img = characters.draw_character(role, emotion, mouth, blink=True, width=120, height=140)
                assert img.mode == "RGBA" and img.size == (120, 140)
                assert img.getchannel("A").getextrema() == (0, 255)          # a character with transparent corners


def test_roleplay_thumbnail_shows_both_characters(tmp_path):
    t = slides.Theme(1920, 1080, "bn", "#f59e0b", "Code Creativity Bd")
    dest = characters.render_roleplay_thumbnail(planner.local_lesson("HTML basics", "bn"), t,
                                                tmp_path / "thumb.jpg", "রাফি", "মায়া")
    img = Image.open(dest)
    assert img.size == (1280, 720)


# ── a full role-play render ────────────────────────────────────────────────────

def test_full_roleplay_render_with_a_fake_voice(tmp_path, monkeypatch):
    """Real ffmpeg render of the dialogue: two voices, one clip per segment, coloured subtitles per character."""
    used = []
    monkeypatch.setattr(tts, "synthesize", _fake_voice(1.4, used))
    s = ts.TutorialSettings()
    s.resolution, s.practice_pause_s = "720p", 2.0
    lesson = planner.local_lesson("HTML basics", "en")
    info = render.render_lesson(lesson, tmp_path / "work", tmp_path / "video.mp4", s)
    v = s.voices()
    assert v["mentor"] in used and v["learner"] in used
    assert info["video_style"] == "roleplay" and info["turns"] == 11
    assert info["speakers"] == {"mentor": "Rafi", "learner": "Maya"}
    assert info["captions"] and all(len(c) == 4 for c in info["captions"])
    assert {c[3] for c in info["captions"]} == {"mentor", "learner"}
    assert all(b[0] > a[1] for a, b in zip(info["captions"], info["captions"][1:]))    # never two lines at once
    ass = (tmp_path / "work" / "captions.ass").read_text(encoding="utf-8")
    assert "Style: Mentor," in ass and "Style: Learner," in ass
    assert ",Learner,,0,0,0,,{\\b1}Maya:" in ass and ",Mentor,,0,0,0,,{\\b1}Rafi:" in ass
    # the sound of the video is exactly the voices end to end, whatever the number of turns
    spoken = sum(tts.pcm_seconds(tmp_path / "work" / f"seg_{i:02d}" / "voice.wav") for i in range(4))
    assert 20 < spoken < 40 and abs(info["duration"] - spoken) < 0.3
    from meditation.render import probe
    p = probe(tmp_path / "video.mp4")
    assert (p["width"], p["height"]) == (1280, 720) and p["has_audio"]
    # a second call reuses everything (a stopped run resumes) and gives the same timeline
    again = render.render_lesson(lesson, tmp_path / "work", tmp_path / "video.mp4", s)
    assert [c[:3] for c in again["captions"]] == [c[:3] for c in info["captions"]]


def test_quiz_question_guess_pause_then_answer(tmp_path, monkeypatch):
    """Mentor reads the question → the Learner says their guess → a pause for the viewer → the answer is explained."""
    monkeypatch.setattr(tts, "synthesize", _fake_voice(0.8))
    s = ts.TutorialSettings()
    s.resolution = "720p"
    voices = s.voices("en")

    def quiz(*turns):
        return _seg("quiz", quiz_question="Which tag?", quiz_options=["<p>", "<h1>", "<div>"], quiz_answer=1,
                    dialogue=list(turns))

    guess = {"speaker": "learner", "emotion": "confused", "text": "Is it B?"}
    lead_in = {"speaker": "mentor", "emotion": "thinking", "text": "So, which one is it?"}
    answer = {"speaker": "mentor", "emotion": "happy", "text": "Good try, but it is C."}
    tl = render._segment_audio(quiz(guess, answer), "quiz", tmp_path, s, voices, "en", 0.0)
    q, guessed, explained = tl["turns"]
    assert [t["role"] for t in tl["turns"]] == ["mentor", "learner", "mentor"]
    assert 0.5 < q["end"] < 1.2 and tl["pause"] == render.QUIZ_PAUSE
    assert guessed["start"] == pytest.approx(q["end"] + render.GAP_SWITCH, abs=0.02)    # the guess follows the question
    assert tl["lead"] == pytest.approx(guessed["end"])                                  # the question stays up through it
    assert explained["start"] == pytest.approx(tl["lead"] + render.QUIZ_PAUSE, abs=0.02)  # the answer after the pause
    assert tl["seconds"] == pytest.approx(explained["end"] + render.TAIL, abs=0.02)
    assert [(c[3], c[2]) for c in tl["captions"] if c[3] == "learner"] == [("learner", "Is it B?")]

    # a lead-in turn of the Mentor before the guess also stays before the answer is shown
    tl2 = render._segment_audio(quiz(lead_in, guess, answer), "quiz", tmp_path / "b", s, voices, "en", 0.0)
    assert [t["role"] for t in tl2["turns"]] == ["mentor", "mentor", "learner", "mentor"]
    assert tl2["lead"] == pytest.approx(tl2["turns"][2]["end"])
    assert tl2["turns"][3]["start"] == pytest.approx(tl2["lead"] + render.QUIZ_PAUSE, abs=0.02)

    # without a guess the viewer simply gets the pause after the question
    tl3 = render._segment_audio(quiz(answer), "quiz", tmp_path / "c", s, voices, "en", 0.0)
    assert tl3["lead"] == pytest.approx(tl3["turns"][0]["end"])
    assert tl3["turns"][1]["start"] == pytest.approx(tl3["lead"] + render.QUIZ_PAUSE, abs=0.02)


def test_pipeline_makes_a_roleplay_video(tmp_path, monkeypatch):
    """The whole pipeline with a fake voice: lesson → video → check → thumbnail → SEO → manifest (not uploaded)."""
    monkeypatch.setattr(tts, "synthesize", _fake_voice(2.5))          # 11 turns = 33 s: long enough to pass the check
    monkeypatch.setattr(planner, "write_lesson", lambda *a, **k: (planner.local_lesson("HTML basics", "en"), "local"))
    monkeypatch.setattr(render, "fetch_photo", lambda q, dest: None)
    monkeypatch.setattr(pipeline, "_notify", lambda text: None)
    s = ts.TutorialSettings()
    s.resolution, s.practice_pause_s, s.output_dir = "720p", 1.0, str(tmp_path / "out")
    result = pipeline.run_one(topic="HTML basics", language="en", minutes=3, dry_run=True, s=s)
    assert result.state == "ready", result.reasons
    man = json.loads((result.out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert man["video_style"] == "roleplay" and man["characters"]["turns"] == 11
    assert man["characters"]["mentor"] == "Rafi" and man["characters"]["learner"] == "Maya"
    assert len(set(man["characters"]["voices"])) == 2
    assert (result.out_dir / "video.mp4").exists() and Image.open(result.out_dir / "thumbnail.jpg").size == (1280, 720)


# ── settings and API ───────────────────────────────────────────────────────────

def test_settings_validate_the_role_play_fields():
    s = ts.TutorialSettings()
    assert not s.validate()
    s.video_style, s.character_style, s.voice_provider = "cartoon", "anime", "openai"
    s.mentor_name, s.speaking_rate, s.learner_pitch = "", "fast", "high"
    problems = " ".join(s.validate())
    for field in ("video_style", "character_style", "voice_provider", "mentor_name", "speaking_rate",
                  "learner_pitch"):
        assert field in problems
    assert ts.safe_name("Ra{fi}\\N") == "RafiN" and ts.safe_name("x" * 40) == "x" * 24 and ts.safe_name(None) == ""
    assert set(ts.as_dict(s)["video_styles"]) == {"roleplay", "slides"}


class _Req:
    def __init__(self, **params):
        self.query_params = params


def test_tutorial_api_status_and_character_preview(tmp_path, monkeypatch):
    from web import tutorial as api
    s = ts.TutorialSettings()
    s.output_dir = str(tmp_path)
    monkeypatch.setattr(api, "_s", lambda: s)
    status = json.loads(asyncio.run(api.tutorial_status()).body)
    assert status["elevenlabs"]["key"] is False or status["elevenlabs"]["ready"] in (True, False)
    assert status["settings"]["video_style"] == "roleplay" and "roleplay" in status["settings"]["video_styles"]
    assert status["settings"]["roleplay_voices"]["mentor"] != status["settings"]["roleplay_voices"]["learner"]
    res = asyncio.run(api.tutorial_characters_preview(_Req(mentor="Tanvir", learner="Ma{ya}\\N", lang="bn")))
    assert res.media_type == "image/png"
    img = Image.open(io.BytesIO(res.body))
    assert img.width > img.height and len(res.body) > 1000
    assert api._videos() == []
