"""Audit Phase 3 — captions, chapters, visual sync, stop flag and run lock."""
import os

import pytest

import assemble
import runcontrol
import seo


# ── SRT timestamps (test_srt_ts) ────────────────────────────────────────────────

@pytest.mark.parametrize("secs,expected", [
    (0, "00:00:00,000"),
    (1.9996, "00:00:02,000"),          # used to give "00:00:01,1000"
    (59.9999, "00:01:00,000"),
    (3661.25, "01:01:01,250"),
])
def test_srt_timestamp_carries_milliseconds(secs, expected):
    assert assemble._ts(secs) == expected


# ── Chapters (test_seo_chapters) ────────────────────────────────────────────────

def _assert_youtube_valid(chapters, duration):
    assert len(chapters) >= seo.MIN_CHAPTERS
    assert chapters[0][0] == 0
    times = [t for t, _ in chapters]
    assert all(b - a >= seo.MIN_CHAPTER_GAP_S for a, b in zip(times, times[1:]))
    assert duration - times[-1] >= seo.MIN_CHAPTER_GAP_S


def test_chapters_follow_outline_and_youtube_rules():
    paras = ["Welcome! Today we talk about AI tools for beginners."] + [
        "Filler sentence about the general topic " * 8 for _ in range(3)] + [
        "Let's look at prompt engineering and how prompts change results. " * 5] + [
        "More filler words to pad the middle of the video " * 8 for _ in range(3)] + [
        "Now automation with Zapier workflows saves hours every week. " * 5] + [
        "Closing filler about subscribing and the recap " * 8 for _ in range(2)]
    script = "\n\n".join(paras)
    outline = {"sections": [
        {"title": "Prompt engineering basics", "key_point": "prompts change results"},
        {"title": "Automating with Zapier", "key_point": "zapier workflows save hours"},
    ]}
    duration = 360.0
    ch = seo.build_chapters(script, outline, duration)
    _assert_youtube_valid(ch, duration)
    names = [n for _, n in ch]
    assert "Prompt engineering basics" in names and "Automating with Zapier" in names
    assert names.index("Prompt engineering basics") < names.index("Automating with Zapier")


@pytest.mark.parametrize("words", [650, 1050, 2000])
def test_chapters_without_outline_never_violate_min_gap(words):
    # 650 and 1050 words used to produce chapters 5 s apart (all dropped by YouTube).
    script = "\n\n".join(" ".join(["word"] * 50) for _ in range(words // 50))
    duration = words / 150 * 60
    ch = seo.build_chapters(script, None, duration)
    if ch:
        _assert_youtube_valid(ch, duration)


def test_too_short_video_gets_no_chapters():
    assert seo.build_chapters("tiny script", None, 20.0) == []


# ── Visual sync ─────────────────────────────────────────────────────────────────

def test_plan_rescaled_to_real_audio_duration():
    plan = [{"duration_s": 10.0}, {"duration_s": 20.0}, {"duration_s": 30.0}]
    out = assemble.rescale_plan_to_audio(plan, 54.0)          # voice ran 10% faster
    assert abs(sum(s["duration_s"] for s in out) - 54.0) < 1e-6
    assert plan[0]["duration_s"] == 10.0                      # input not mutated


def test_caption_text_comes_from_script():
    segments = [
        {"start": 0.0, "end": 2.0, "text": " Today we use cloud AI.",
         "words": [{"word": " Today"}, {"word": " we"}, {"word": " use"}, {"word": " cloud"}, {"word": " AI."}]},
    ]
    out = assemble.align_segments_to_script(segments, "Today we use Claude AI.")
    assert out[0]["text"] == "Today we use Claude AI."
    assert out[0]["start"] == 0.0 and out[0]["end"] == 2.0


# ── Stop flag + run lock ────────────────────────────────────────────────────────

@pytest.fixture
def rc(tmp_path, monkeypatch):
    monkeypatch.setattr(runcontrol, "LOCK_FILE", tmp_path / "run.lock")
    monkeypatch.setattr(runcontrol, "STOP_FILE", tmp_path / "STOP")
    return runcontrol


def test_stop_flag_roundtrip(rc):
    assert not rc.stop_requested()
    rc.request_stop()
    assert rc.stop_requested()
    rc.clear_stop()
    assert not rc.stop_requested()


def test_run_lock_is_exclusive_and_recovers_stale(rc):
    assert rc.acquire_run_lock()
    assert rc.lock_holder() == os.getpid()
    assert not rc.acquire_run_lock()            # held by a live process (us)
    rc.release_run_lock()
    assert rc.lock_holder() is None
    rc.LOCK_FILE.write_text("999999")            # crashed run's leftover
    assert rc.acquire_run_lock()
    rc.release_run_lock()
