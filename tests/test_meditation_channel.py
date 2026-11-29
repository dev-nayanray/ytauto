"""Meditation channel automation: scheduling, rotation, resume, never-double-upload."""
import json
from datetime import datetime, timezone

import pytest

import meditation_channel as mc


@pytest.fixture
def chan(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MEDITATION_OUTPUT", tmp_path)
    monkeypatch.setattr(mc, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(mc, "LOCK_FILE", tmp_path / ".run.lock")
    monkeypatch.setattr(mc, "TOKEN_FILE", tmp_path / "token.json")
    (tmp_path / "token.json").write_text("{}")
    monkeypatch.setattr(mc, "post_live_comments", lambda s: None)
    monkeypatch.setattr(mc, "_notify", lambda t: None)
    rendered = []

    def fake_produce(theme, minutes, seed=None, out_dir=None, avoid_titles=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        rendered.append((theme, minutes, set(avoid_titles)))
        (out_dir / "seo.json").write_text(json.dumps({"title": f"T{len(rendered)}"}))
        return out_dir
    monkeypatch.setattr(mc, "produce", fake_produce)
    s = mc.load_state()
    s["channel"] = {"id": "UC_med", "title": "Calm"}
    mc.save_state(s)
    return rendered


def test_next_slot_skips_full_days(monkeypatch):
    monkeypatch.setattr(mc, "PUBLISH_HOUR", 14)
    monkeypatch.setattr(mc, "PER_DAY", 1)
    now = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    state = {"videos": [{"publish_at": "2026-12-01T14:00:00+00:00"}]}
    assert mc.next_slot(state, now) == datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
    late = datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc)      # < 1 h before today's slot
    assert mc.next_slot({"videos": []}, late).day == 2


def test_rotation_and_unique_titles(chan, monkeypatch):
    monkeypatch.setenv("MEDITATION_THEMES", "deep_sleep,focus")
    monkeypatch.setenv("MEDITATION_MINUTES", "90,120")
    uploads = []

    def fake_upload(state, entry):
        entry.update(video_id=f"v{len(uploads)}", publish_at="2026-12-01T14:00:00+00:00",
                     uploaded_at=datetime.now(timezone.utc).isoformat())
        uploads.append(entry["folder"])
    monkeypatch.setattr(mc, "upload", fake_upload)
    for _ in range(3):
        assert mc.run(dry_run=False) == 0
    assert [(t, m) for t, m, _ in chan] == [("deep_sleep", 90), ("focus", 120), ("deep_sleep", 90)]
    assert chan[2][2] == {"T1", "T2"}                     # earlier titles are avoided
    assert len(set(uploads)) == 3                         # each run its own folder


def test_failed_upload_is_resumed_not_rerendered_as_new(chan, monkeypatch):
    calls = {"n": 0}

    def flaky_upload(state, entry):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("network down")
        entry.update(video_id="vid", publish_at="2026-12-01T14:00:00+00:00",
                     uploaded_at=datetime.now(timezone.utc).isoformat())
    monkeypatch.setattr(mc, "upload", flaky_upload)
    assert mc.run(dry_run=False) == 1
    assert mc.run(dry_run=False) == 0
    state = mc.load_state()
    assert len(state["videos"]) == 1 and state["videos"][0]["video_id"] == "vid"
    assert state["run"] == 1


def test_not_connected_refuses_to_upload(chan, monkeypatch):
    s = mc.load_state()
    s["channel"] = None
    mc.save_state(s)
    assert mc.run(dry_run=False) == 2
    assert chan == []
