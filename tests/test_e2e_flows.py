"""
End-to-end flows beyond the happy path (real pipeline + FFmpeg, fake services):
  * a weak video is held by the Quality Gate, then uploads only once approved
  * a stage failure re-queues the keyword, and the next run resumes from cache
  * the daily cap pushes the next day's video to the next free publish day
  * a Short is generated (1080x1920, <= 58 s) and scheduled after its video
"""
import json
import sys
from datetime import datetime

import pytest

import e2e_support as e2e
from e2e_support import HAVE_FFMPEG, KEYWORD, FakeAnthropic, _probe, make_env

pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not installed")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    yield from make_env(tmp_path, monkeypatch)


def _run(monkeypatch, count=1):
    import master
    monkeypatch.setattr(sys, "argv", ["master.py", "--count", str(count)])
    try:
        master.main()
        return 0
    except SystemExit as exc:
        return exc.code or 0


def _slug(kw=KEYWORD):
    from config import slugify
    return slugify(kw)


def test_weak_video_is_held_then_uploads_after_approval(env, monkeypatch):
    import db
    import upload
    FakeAnthropic.title_axis_score = 2                    # every title scores 20/100
    assert _run(monkeypatch) == 0                          # held counts as handled, not failed
    d = env.out / _slug()
    assert (d / "held_for_review.json").exists()
    assert not (d / "uploaded.txt").exists()
    env.yt.videos().insert.assert_not_called()
    held = json.loads((d / "held_for_review.json").read_text())
    assert any("title score" in r for r in held["reasons"])
    assert db.get_video(_slug())["state"] == "held"

    seo = json.loads((d / "seo.json").read_text())
    with pytest.raises(upload.PublishBlocked):
        upload.upload_video(d / "video.mp4", d / "thumbnail.jpg", seo, datetime.now().astimezone(), d)
    vid = upload.upload_video(d / "video.mp4", d / "thumbnail.jpg", seo,
                              datetime.now().astimezone(), d, approved=True)
    assert vid == "VIDpytest01" and (d / "uploaded.txt").exists()


def test_failed_stage_requeues_and_next_run_resumes_from_cache(env, monkeypatch):
    import db
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)      # skip the voice retry back-off
    e2e.TTS_FAILURES["remaining"] = 1000                   # voice service down: every retry/fallback fails
    assert _run(monkeypatch) == 1
    e2e.TTS_FAILURES["remaining"] = 0
    v = db.get_video(_slug())
    assert v["state"] == "failed" and v["last_error"].startswith("voice")
    item = next(i for i in env.kq.load_queue() if i["keyword"] == KEYWORD)
    assert item["attempts"] == 1                           # kept, not lost

    # Second run: the script is cached — no new draft call — and it completes.
    # (The keyword is now at the back of the queue, so give it priority.)
    env.kq.remove_keyword(KEYWORD)
    for f in [i["keyword"] for i in env.kq.load_queue() if i["keyword"].startswith("pytest e2e filler")]:
        env.kq.remove_keyword(f)
    env.kq.add_keywords([KEYWORD] + [f"pytest e2e filler {i}" for i in range(5)])
    FakeAnthropic.calls = []
    assert _run(monkeypatch) == 0
    assert "draft" not in FakeAnthropic.calls
    assert db.get_video(_slug())["state"] == "scheduled"


def test_daily_cap_schedules_next_video_on_the_next_day(tmp_path, monkeypatch):
    second = "pytest e2e free ai video editors"
    gen = make_env(tmp_path, monkeypatch, keywords=[KEYWORD, second])
    env = next(gen)
    try:
        import upload
        monkeypatch.setattr(upload, "MAX_UPLOADS_PER_DAY", 1)
        assert _run(monkeypatch) == 0
        FakeAnthropic.script = e2e.SCRIPT_2          # a genuinely different second video
        assert _run(monkeypatch) == 0
        first_at = datetime.fromisoformat((env.out / _slug(KEYWORD) / "publish_at.txt").read_text())
        second_at = datetime.fromisoformat((env.out / _slug(second) / "publish_at.txt").read_text())
        assert (second_at.date() - first_at.date()).days == 1
    finally:
        next(gen, None)


def test_short_is_vertical_and_scheduled_after_its_video(env, monkeypatch):
    import requests
    import shorts

    assert _run(monkeypatch) == 0
    d = env.out / _slug()

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"videos": [{"id": i, "video_files": [
                {"link": f"fake://short-{i}.mp4", "width": 1080, "height": 1920},
                {"link": f"fake://short-{i}-sd.mp4", "width": 240, "height": 426}]} for i in range(3)]}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp())
    monkeypatch.setattr(shorts, "PEXELS_API_KEY", "fake")

    short = shorts.generate_short(KEYWORD, d)
    import subprocess
    w, h = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=width,height", "-of", "csv=p=0", str(short)],
                          capture_output=True, text=True).stdout.strip().split(",")
    assert (int(w), int(h)) == (1080, 1920)
    assert _probe(short) <= 58.5

    shorts.upload_short(short, KEYWORD, d)
    body = env.yt.videos().insert.call_args.kwargs["body"]
    main_at = datetime.fromisoformat((d / "publish_at.txt").read_text())
    short_at = datetime.fromisoformat(body["status"]["publishAt"].replace("Z", "+00:00"))
    assert short_at > main_at and body["status"]["privacyStatus"] == "private"
    assert "#Shorts" in body["snippet"]["title"]


def test_one_flaky_voice_response_is_retried_and_the_video_completes(env, monkeypatch):
    """The free voice service sometimes drops a request; one failure must not fail the whole video."""
    import db
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    e2e.TTS_FAILURES["remaining"] = 1
    assert _run(monkeypatch) == 0
    assert db.get_video(_slug())["state"] == "scheduled"
