"""AI Operations Manager — Phase 5: watchdog checks, safe auto-repair and alerts."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

import runcontrol
from ops import store, tools, watchdog


@pytest.fixture(autouse=True)
def defaults():
    import state_store
    state_store.save("ops_settings", {"notify_telegram": False})
    state_store.save("ops_watchdog_notified", {})
    yield
    state_store.save("ops_settings", {})


@pytest.fixture
def run_files(tmp_path, monkeypatch):
    files = {}
    for name in ("LOCK_FILE", "STOP_FILE", "MEDITATION_LOCK_FILE", "MEDITATION_STOP_FILE",
                 "TUTORIAL_LOCK_FILE", "TUTORIAL_STOP_FILE"):
        files[name] = tmp_path / name.lower()
        monkeypatch.setattr(runcontrol, name, files[name])
    return files


def test_stale_lock_and_stop_are_auto_fixed(run_files, monkeypatch):
    run_files["MEDITATION_LOCK_FILE"].write_text("999999")      # dead pid
    run_files["STOP_FILE"].write_text("stop")
    monkeypatch.setattr(watchdog, "CHECKS", (watchdog.check_run_control,))
    res = asyncio.run(watchdog.run(actor="pytest"))
    assert not run_files["MEDITATION_LOCK_FILE"].exists() and not run_files["STOP_FILE"].exists()
    assert len(res["auto_fixed"]) == 2 and res["summary"]["status"] == "ok"
    assert any(a["tool"] == "auto_fix" for a in store.list_audit(10))


def test_live_lock_is_never_removed(run_files, monkeypatch):
    run_files["LOCK_FILE"].write_text(str(os.getpid()))         # this process: alive
    run_files["STOP_FILE"].write_text("stop")
    monkeypatch.setattr(watchdog, "CHECKS", (watchdog.check_run_control,))
    res = asyncio.run(watchdog.run(actor="pytest"))
    assert run_files["LOCK_FILE"].exists() and run_files["STOP_FILE"].exists()
    assert res["auto_fixed"] == []


def test_observe_mode_does_not_repair(run_files, monkeypatch):
    import state_store
    state_store.save("ops_settings", {"notify_telegram": False, "autonomy": "observe"})
    run_files["LOCK_FILE"].write_text("999999")
    monkeypatch.setattr(watchdog, "CHECKS", (watchdog.check_run_control,))
    res = asyncio.run(watchdog.run(actor="pytest"))
    assert run_files["LOCK_FILE"].exists() and res["findings"][0]["id"] == "stale_lock_main"


def test_services_checks(monkeypatch):
    import cost_tracker
    import yt_quota
    monkeypatch.setattr(cost_tracker, "is_anthropic_known_exhausted", lambda: True)
    monkeypatch.setattr(cost_tracker, "check_budget",
                        lambda: {"within_budget": True, "spent": 45.0, "budget": 50.0, "pct_used": 90.0})
    monkeypatch.setattr(yt_quota, "summary", lambda: {"exhausted": True, "units_used_estimate": 10000})
    ids = {f["id"]: f["severity"] for f in watchdog.check_services()}
    assert ids["anthropic_credit"] == "critical" and ids["budget"] == "warning" and ids["yt_quota"] == "warning"


def test_missed_schedule(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "_base", lambda: tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "schedule.json").write_text(json.dumps({"enabled": True, "time": "09:00", "count": 2,
                                                        "meditation": {"enabled": False}}))
    (tmp_path / "data" / "scheduler_state.json").write_text(json.dumps({"last_fired_date": "2026-12-01"}))
    out = watchdog.check_schedules(datetime(2026, 12, 6, 15, 0))
    assert out and out[0]["fix"] == {"tool": "start_pipeline", "params": {"pipeline": "main", "count": 2}}
    (tmp_path / "data" / "scheduler_state.json").write_text(json.dumps({"last_fired_date": "2026-12-06"}))
    assert watchdog.check_schedules(datetime(2026, 12, 6, 15, 0)) == []
    # before today's run is due, yesterday's run is what counts
    (tmp_path / "data" / "scheduler_state.json").write_text(json.dumps({"last_fired_date": "2026-12-05"}))
    assert watchdog.check_schedules(datetime(2026, 12, 6, 8, 0)) == []


def test_stuck_and_failed_videos(monkeypatch):
    import db
    old = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
    recent = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(db, "get_video_states", lambda: [
        {"slug": "pytest_stuck", "state": "voiced", "state_updated_at": old},
        {"slug": "pytest_fail", "state": "failed", "state_updated_at": recent, "last_error": "boom"},
        {"slug": "pytest_done", "state": "published", "state_updated_at": old}])
    monkeypatch.setattr(tools, "running_pipelines", lambda: {"main": None, "meditation": None, "tutorial": None})
    ids = {f["id"]: f for f in watchdog.check_stuck_videos()}
    assert "pytest_stuck" in ids["stuck_videos"]["detail"] and "boom" in ids["failed_videos"]["detail"]
    monkeypatch.setattr(tools, "running_pipelines", lambda: {"main": 123})
    assert "stuck_videos" not in {f["id"] for f in watchdog.check_stuck_videos()}


def test_notify_dedupes(monkeypatch):
    import telegram_bot
    sent = []
    monkeypatch.setattr(telegram_bot, "send", lambda text: sent.append(text) or True)
    f = [watchdog._f("pytest_x", "critical", "Broken", "detail"), watchdog._f("pytest_i", "info", "fyi")]
    watchdog._notify(f)
    watchdog._notify(f)
    assert len(sent) == 1 and "Broken" in sent[0] and "fyi" not in sent[0]


def test_check_failure_is_contained(monkeypatch):
    def broken():
        raise RuntimeError("nope")
    monkeypatch.setattr(watchdog, "CHECKS", (broken,))
    out = watchdog.run_checks()
    assert out[0]["id"] == "check_broken" and out[0]["severity"] == "info"


def test_tools_registered():
    tools.load_all()
    assert tools.REGISTRY["health_check"].tier == "read"
    assert tools.REGISTRY["repair_system"].tier == "safe"
