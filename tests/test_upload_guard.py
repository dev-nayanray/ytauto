"""Phase 1 — the single publish guard every upload path goes through."""
from datetime import datetime, timedelta, timezone

import pytest

import upload


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(upload, "OUTPUT_DIR", tmp_path)
    return tmp_path


def _video(out, name, publish_at=None, uploaded=False):
    d = out / name
    d.mkdir()
    if publish_at:
        (d / "publish_at.txt").write_text(publish_at.isoformat(), encoding="utf-8")
    if uploaded:
        (d / "uploaded.txt").write_text("vid123", encoding="utf-8")
    return d


def test_guard_blocks_rejected_and_unapproved_holds(out):
    d = _video(out, "v1")
    assert upload.publish_guard(d) == (True, "")
    (d / "held_for_review.json").write_text("{}")
    assert upload.publish_guard(d)[0] is False
    assert upload.publish_guard(d, approved=True)[0] is True
    (d / "rejected.json").write_text("{}")
    assert upload.publish_guard(d, approved=True)[0] is False


def test_scheduled_mode_moves_to_next_free_day(out, monkeypatch):
    monkeypatch.setattr(upload, "YOUTUBE_PRIVACY", "scheduled")
    monkeypatch.setattr(upload, "MAX_UPLOADS_PER_DAY", 1)
    t = datetime(2030, 1, 10, 14, 0, tzinfo=timezone.utc)
    _video(out, "a", publish_at=t)
    _video(out, "b", publish_at=t + timedelta(days=1, hours=3))
    slot = upload.next_publish_slot(t)
    assert slot == t + timedelta(days=2)          # Jan 10 and 11 are taken


def test_immediate_mode_refuses_when_cap_used(out, monkeypatch):
    monkeypatch.setattr(upload, "YOUTUBE_PRIVACY", "public")
    monkeypatch.setattr(upload, "MAX_UPLOADS_PER_DAY", 1)
    now = datetime.now(timezone.utc)
    assert upload.next_publish_slot(now) is not None
    _video(out, "done", uploaded=True)
    assert upload.next_publish_slot(now) is None


def test_upload_video_raises_for_held_video_without_touching_youtube(out, monkeypatch):
    d = _video(out, "held")
    (d / "held_for_review.json").write_text("{}")
    monkeypatch.setattr(upload, "get_youtube_service",
                        lambda: (_ for _ in ()).throw(AssertionError("must not reach YouTube")))
    with pytest.raises(upload.PublishBlocked):
        upload.upload_video(d / "video.mp4", d / "thumb.jpg", {"title": "t"},
                            datetime.now(timezone.utc), d)
    assert not (d / "publish_at.txt").exists()


def test_failed_upload_releases_reserved_slot(out, monkeypatch):
    d = _video(out, "fails")
    monkeypatch.setattr(upload, "YOUTUBE_PRIVACY", "scheduled")

    def boom():
        raise RuntimeError("network down")
    monkeypatch.setattr(upload, "get_youtube_service", boom)
    with pytest.raises(RuntimeError):
        upload.upload_video(d / "video.mp4", d / "thumb.jpg", {"title": "t"},
                            datetime.now(timezone.utc) + timedelta(hours=2), d)
    assert not (d / "publish_at.txt").exists()
    assert not (d / "uploaded.txt").exists()


def test_sanitize_metadata_respects_youtube_limits():
    title, desc, tags = upload.sanitize_metadata(
        "<b>" + "x" * 150, "é" * 4000, [f"tag number {i}" for i in range(80)] + ["dup", "DUP"])
    assert "<" not in title and len(title) <= 100
    assert len(desc.encode("utf-8")) <= 5000
    assert upload._tags_length(tags) <= 500
    assert not any("<" in t or ">" in t for t in tags)
