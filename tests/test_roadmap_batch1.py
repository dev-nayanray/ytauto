"""Roadmap batch 1 — LLM preflight, config validation, health, content policy, state store."""
import threading
from unittest import mock

import pytest

import config
import content_policy
import cost_tracker
import security
import state_store


# ── #4 LLM preflight ────────────────────────────────────────────────────────────

def test_preflight_refuses_without_api_key(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    ok, reason = cost_tracker.anthropic_preflight()
    assert not ok and "not set" in reason


def test_preflight_passes_when_healthy(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "k")
    ok, _ = cost_tracker.anthropic_preflight()       # conftest forces "not exhausted"
    assert ok


def test_preflight_probes_and_refuses_when_credit_still_exhausted(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "k")
    state = {"exhausted": True}
    monkeypatch.setattr(cost_tracker, "is_anthropic_known_exhausted", lambda: state["exhausted"])
    monkeypatch.setattr(cost_tracker, "record_anthropic_failure", lambda e: None)

    class Boom:
        def __init__(self, *a, **k):
            self.messages = self

        def create(self, **k):
            raise RuntimeError("Your credit balance is too low")
    with mock.patch("anthropic.Anthropic", Boom):
        ok, reason = cost_tracker.anthropic_preflight()
    assert not ok and "credit" in reason


# ── #5 config validation ────────────────────────────────────────────────────────

def test_bad_int_env_does_not_crash(monkeypatch):
    config._CONFIG_PROBLEMS.clear()
    monkeypatch.setenv("TARGET_VIDEO_MINUTES", "six")
    assert config._int_env("TARGET_VIDEO_MINUTES", 6, 1, 60) == 6
    assert any("not a whole number" in m for _, m in config._CONFIG_PROBLEMS)
    config._CONFIG_PROBLEMS.clear()


def test_validate_config_flags_errors(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(config, "YOUTUBE_PRIVACY", "everyone")
    monkeypatch.setattr(config, "TTS_RATE", "fast")
    problems = config.validate_config(for_pipeline=True)
    errors = [m for lvl, m in problems if lvl == "error"]
    assert any("ANTHROPIC_API_KEY" in m for m in errors)
    assert any("YOUTUBE_PRIVACY" in m for m in errors)
    assert any("TTS_RATE" in m for m in errors)
    # Dashboard mode downgrades missing keys to warnings
    dash = config.validate_config(for_pipeline=False)
    assert all("ANTHROPIC_API_KEY" not in m for lvl, m in dash if lvl == "error")


# ── #9 health probe is the only public path ─────────────────────────────────────

def test_healthz_is_public_everything_else_is_not():
    assert security._PUBLIC_PATHS == {"/healthz"}


# ── #10 content policy ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("topic", [
    "this is the top artificial intelligence ai chip stock to buy",
    "make $500 a day guaranteed with ChatGPT",
    "photoshop crack download",
    "AI can cure cancer",
    "AI and the 2026 election",
])
def test_risky_topics_are_flagged(topic):
    assert not content_policy.check_topic(topic).ok


@pytest.mark.parametrize("topic", [
    "best AI tools for beginners 2026",
    "how to make money with AI side hustle",
    "we crack the code on ChatGPT prompts",
    "vote for your favorite AI tool in the comments",
    "python automation for excel",
])
def test_normal_topics_pass(topic):
    assert content_policy.check_topic(topic).ok


def test_channel_blocklist(monkeypatch):
    monkeypatch.setattr(content_policy, "_extra_blocklist", lambda: ["competitor brand"])
    res = content_policy.check_text("Why Competitor Brand is bad")
    assert not res.ok and res.issues[0][0] == "channel_blocklist"


def test_gate_holds_policy_violations(tmp_path):
    import quality_gate as qg
    sp = tmp_path / "script.txt"
    sp.write_text("Here is why this AI stock to buy will explode. " * 30)
    with mock.patch.object(qg, "_get_topic_score", return_value=90.0), \
         mock.patch.object(qg, "_get_chosen_variant_score", return_value=90.0), \
         mock.patch.object(qg, "_channel_avg_pct_viewed", return_value=50.0):
        res = qg.run_gate("pytest_policy", "top ai chip stock to buy", sp, visual_coverage_ratio=1.0)
    assert res.passed is False and res.checks["content_policy"] is False


# ── #2 state store ──────────────────────────────────────────────────────────────

def test_state_store_migrates_legacy_file(tmp_path):
    legacy = tmp_path / "goals.json"
    legacy.write_text('[{"title": "1000 subs"}]')
    assert state_store.load("pytest_goals", [], legacy=legacy) == [{"title": "1000 subs"}]
    assert not legacy.exists() and (tmp_path / "goals.json.migrated").exists()


def test_state_store_update_is_atomic_across_threads():
    state_store.save("pytest_counter", {"n": 0})

    def bump():
        for _ in range(25):
            state_store.update("pytest_counter", lambda d: {"n": d["n"] + 1})
    threads = [threading.Thread(target=bump) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state_store.load("pytest_counter")["n"] == 100


def test_load_returns_independent_default():
    a = state_store.load("pytest_missing", {"x": []})
    a["x"].append(1)
    assert state_store.load("pytest_missing", {"x": []}) == {"x": []}


# ── #3 per-video state machine ──────────────────────────────────────────────────

def test_video_state_transitions_and_failure_reason():
    import db
    db.set_video_state("pytest_sm", "planned", keyword="kw")
    db.set_video_state("pytest_sm", "failed", error="voice: edge-tts timeout")
    v = db.get_video("pytest_sm")
    assert v["state"] == "failed" and "edge-tts" in v["last_error"]
    db.set_video_state("pytest_sm", "scheduled", video_id="abc")
    v = db.get_video("pytest_sm")
    assert v["state"] == "scheduled" and v["last_error"] is None
    with pytest.raises(ValueError):
        db.set_video_state("pytest_sm", "teleported")


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    import sqlite3
    import db
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE videos (slug TEXT PRIMARY KEY, keyword TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    conn.commit(); conn.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    db.set_video_state("pytest_old", "planned")
    assert db.get_video("pytest_old")["state"] == "planned"


def test_scheduled_video_becomes_published(tmp_path, monkeypatch):
    import db
    import upload
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(upload, "OUTPUT_DIR", tmp_path)
    d = tmp_path / "pytest_pub"
    d.mkdir()
    (d / "uploaded.txt").write_text("vid")
    (d / "publish_at.txt").write_text((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat())
    (d / "engagement_comment.txt").write_text("vid")       # comment already done
    db.set_video_state("pytest_pub", "scheduled")
    upload.post_publish_tasks()
    assert db.get_video("pytest_pub")["state"] == "published"


# ── settings merge bug + caption presets ────────────────────────────────────────

def test_partial_settings_save_keeps_other_keys(tmp_path, monkeypatch):
    import channel_settings as cs
    monkeypatch.setattr(cs, "SETTINGS_FILE", tmp_path / "channel_settings.json")
    cs.save({"monthly_budget_usd": 120.0, "competitor_channel_ids": ["UCabc"]})
    cs.save({"voice_style": "casual"})                  # what the Settings page sends
    s = cs.load()
    assert s["monthly_budget_usd"] == 120.0
    assert s["competitor_channel_ids"] == ["UCabc"]
    assert s["voice_style"] == "casual"


def test_caption_style_preset_from_settings(monkeypatch):
    import assemble
    import channel_settings as cs
    monkeypatch.setattr(cs, "get", lambda k, d=None: "bold_yellow" if k == "caption_style" else d)
    assert assemble.caption_style() == assemble.CAPTION_PRESETS["bold_yellow"]
    monkeypatch.setattr(cs, "get", lambda k, d=None: "nonsense")
    assert assemble.caption_style() == assemble.CAPTION_PRESETS["classic"]
