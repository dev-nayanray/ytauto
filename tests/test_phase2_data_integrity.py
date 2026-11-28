"""Audit Phase 2 — data integrity: SQLite-backed queue/costs, atomic JSON, .part media writes."""
import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest

import db
import jsonio
import keywords_queue as kq
import cost_tracker
from conftest import TEST_PREFIX


@pytest.fixture(autouse=True)
def _clean_tables():
    yield
    with db.get_conn() as conn:
        conn.execute("DELETE FROM keyword_queue WHERE keyword_lc LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM cost_log WHERE slug LIKE ?", (f"{TEST_PREFIX}%",))


# ── keyword queue (test_queue_requeue) ──────────────────────────────────────────

def test_peek_does_not_remove(monkeypatch):
    kq.add_keywords([f"{TEST_PREFIX}alpha", f"{TEST_PREFIX}beta"])
    mine = [k for k in kq.peek_keywords(100) if k.startswith(TEST_PREFIX)]
    assert mine == [f"{TEST_PREFIX}alpha", f"{TEST_PREFIX}beta"]
    assert len([k for k in kq.peek_keywords(100) if k.startswith(TEST_PREFIX)]) == 2


def test_failed_keyword_is_requeued_at_back_then_dropped():
    a, b = f"{TEST_PREFIX}fails", f"{TEST_PREFIX}other"
    kq.add_keywords([a, b])
    assert kq.record_failure(a, "boom") is True
    mine = [k for k in kq.peek_keywords(100) if k.startswith(TEST_PREFIX)]
    assert mine == [b, a]                                   # moved to the back, still queued
    row = next(i for i in kq.load_queue() if i["keyword"] == a)
    assert row["attempts"] == 1 and row["last_error"] == "boom"
    for _ in range(kq.MAX_ATTEMPTS - 1):
        kq.record_failure(a)
    assert a not in kq.peek_keywords(100)                   # dropped after MAX_ATTEMPTS


def test_failed_research_keyword_is_added_to_queue():
    kw = f"{TEST_PREFIX}from_research"
    assert kw not in kq.peek_keywords(100)
    kq.record_failure(kw, "network")
    assert kw in kq.peek_keywords(100)


def test_complete_removes_and_duplicates_are_ignored():
    kw = f"{TEST_PREFIX}done"
    assert kq.add_keywords([kw, kw.upper()]) == 1
    assert kq.complete_keyword(kw) is True
    assert kw not in kq.peek_keywords(100)


def test_legacy_queue_json_is_migrated(tmp_path, monkeypatch):
    legacy = tmp_path / "keywords_queue.json"
    legacy.write_text(json.dumps([{"keyword": f"{TEST_PREFIX}legacy", "added_by": "user"}]))
    monkeypatch.setattr(kq, "QUEUE_FILE", legacy)
    monkeypatch.setattr(kq, "_migrated", False)
    assert f"{TEST_PREFIX}legacy" in kq.peek_keywords(100)
    assert not legacy.exists() and legacy.with_suffix(".json.migrated").exists()


# ── cost log ────────────────────────────────────────────────────────────────────

def test_cost_log_appends_without_rewriting(monkeypatch, tmp_path):
    monkeypatch.setattr(cost_tracker, "COST_LOG_FILE", tmp_path / "absent.json")
    monkeypatch.setattr(cost_tracker, "_migrated", False)
    before = len(cost_tracker._load())
    cost_tracker.log_usage("script", "claude-sonnet-4-6", 1000, 500, slug=f"{TEST_PREFIX}v")
    cost_tracker.log_usage("seo", "claude-sonnet-4-6", 1000, 500, slug=f"{TEST_PREFIX}v")
    assert len(cost_tracker._load()) == before + 2


def test_corrupt_legacy_cost_file_is_not_wiped(monkeypatch, tmp_path):
    legacy = tmp_path / "cost_log.json"
    legacy.write_text("{not json")
    monkeypatch.setattr(cost_tracker, "COST_LOG_FILE", legacy)
    monkeypatch.setattr(cost_tracker, "_migrated", False)
    cost_tracker._load()
    assert legacy.read_text() == "{not json"     # left for a human, never overwritten


# ── atomic JSON ─────────────────────────────────────────────────────────────────

def test_atomic_write_json_roundtrip_and_no_temp_left(tmp_path):
    p = tmp_path / "s.json"
    jsonio.atomic_write_json(p, {"a": 1})
    assert jsonio.read_json(p) == {"a": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["s.json"]


def test_read_json_keeps_corrupt_file_aside(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{oops")
    assert jsonio.read_json(p, default={}) == {}
    assert (tmp_path / "s.json.corrupt").exists()


# ── media .part writes ──────────────────────────────────────────────────────────

def test_ffmpeg_failure_leaves_no_output(tmp_path, monkeypatch):
    import assemble
    out = tmp_path / "video.mp4"

    def fake_run(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"half a video")          # ffmpeg wrote partially…
        return subprocess.CompletedProcess(cmd, 1, "", "boom")  # …then crashed
    monkeypatch.setattr(assemble.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError):
        assemble._ffmpeg("-i", "x", str(out))
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []


def test_ffmpeg_success_renames_into_place(tmp_path, monkeypatch):
    import assemble
    out = tmp_path / "video.mp4"

    def fake_run(cmd, **kw):
        assert cmd[-1].endswith("video.part.mp4")
        Path(cmd[-1]).write_bytes(b"ok")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(assemble.subprocess, "run", fake_run)
    assemble._ffmpeg("-i", "x", str(out))
    assert out.read_bytes() == b"ok"


# ── slugs ───────────────────────────────────────────────────────────────────────

def test_slugify_short_keywords_unchanged_long_ones_disambiguated():
    from config import slugify
    assert slugify("Best AI Tools 2026!") == "best_ai_tools_2026"
    a = slugify("how to automate " + "x" * 60 + " with python")
    b = slugify("how to automate " + "x" * 60 + " with zapier")
    assert a != b and len(a) <= 60 and len(b) <= 60
