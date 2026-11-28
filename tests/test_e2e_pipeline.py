"""
End-to-end smoke test: runs the REAL pipeline (master.main) for one keyword.

Real: keyword queue, config validation, run lock, script stages, visual
plan, FFmpeg scaling/concat/render with burned-in captions, SEO + chapters,
thumbnail concepts (Pillow) + JPEG size guard, Quality Gate, content policy,
publish guard + slot scheduling, sentinel files, per-video state machine,
idea/queue lifecycle, cost logging.

Faked (no network, no paid APIs): Anthropic (canned replies per prompt
type), edge-tts (FFmpeg sine tone of matching length), Whisper (evenly
spaced word timestamps), Pexels (FFmpeg test-pattern clips), YouTube
(in-memory upload service) — see e2e_support.py.

Needs ffmpeg + ffprobe on PATH; skipped otherwise. Takes ~30-90 s.
"""
import json
import sys

import pytest

from e2e_support import HAVE_FFMPEG, KEYWORD, FakeAnthropic, _probe, make_env

pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not installed")]


@pytest.fixture
def pipeline_env(tmp_path, monkeypatch):
    yield from make_env(tmp_path, monkeypatch)


def test_full_pipeline_produces_and_schedules_a_video(pipeline_env, monkeypatch):
    import db
    import master
    monkeypatch.setattr(sys, "argv", ["master.py", "--count", "1"])
    try:
        master.main()
    except SystemExit as exc:
        assert exc.code in (0, None), f"pipeline exited with {exc.code}"

    from config import slugify
    slug = slugify(KEYWORD)
    d = pipeline_env.out / slug

    # Every stage produced its artifact (and no half-written .part files remain)
    for name in ("script.txt", "outline.json", "voice.mp3", "video.mp4", "seo.json", "thumbnail.jpg",
                 "uploaded.txt", "publish_at.txt"):
        assert (d / name).exists(), f"missing {name}"
    assert not list(d.rglob("*.part*"))

    # Video length matches the narration (visual plan rescaled to real audio)
    assert abs(_probe(d / "video.mp4") - _probe(d / "voice.mp3")) < 1.0

    # Captions use the script's own words
    srt = (d / "work" / "captions.srt").read_text()
    assert "Stop scrolling." in srt and ",1000" not in srt

    # SEO: Title AI title, sanitized tags, valid chapters, placeholders resolved
    seo = json.loads((d / "seo.json").read_text())
    assert seo["title"].startswith("7 Free AI Tools")
    body = pipeline_env.yt.videos().insert.call_args.kwargs["body"]
    assert all("<" not in t for t in body["snippet"]["tags"])
    assert "[CHANNEL_LINK]" not in body["snippet"]["description"]
    assert body["status"]["privacyStatus"] == "private" and "publishAt" in body["status"]

    # Thumbnail under YouTube's 2 MB limit
    assert (d / "thumbnail.jpg").stat().st_size < 2_000_000

    # Gate passed on real (non-placeholder) scores; state machine reached "scheduled"
    v = db.get_video(slug)
    assert v["gate_passed"] == 1
    assert v["state"] == "scheduled" and v["video_id"] == "VIDpytest01"
    assert (d / "uploaded.txt").read_text() == "VIDpytest01"

    # Keyword left the queue only after success; lock released
    assert KEYWORD not in pipeline_env.kq.peek_keywords(100)
    import runcontrol
    assert runcontrol.lock_holder() is None

    # All AI stages were exercised
    for stage in ("outline", "hook_gen", "hook_score", "draft", "pass", "fact_check", "visual_plan",
                  "title_gen", "title_score", "seo", "vision"):
        assert stage in FakeAnthropic.calls, f"stage {stage} never called"
