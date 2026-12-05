"""AI Operations Manager — Phase 4: reports, earnings/YPP, calendar and the ops loop."""
import asyncio
from datetime import date, datetime

import pytest

from ops import inventory, reports, scheduler, store, tools
from ops import settings as ops_settings


@pytest.fixture(autouse=True)
def defaults():
    import state_store
    state_store.save("ops_settings", {"notify_telegram": False})
    state_store.save("ops_scheduler_state", {})
    yield
    state_store.save("ops_settings", {})


def test_ypp_math():
    y = reports._ypp(250, 1000.0)
    assert y["subscribers_pct"] == 25.0 and y["watch_hours_pct"] == 25.0
    assert y["subscribers_to_go"] == 750 and y["watch_hours_to_go"] == 3000.0 and not y["eligible"]
    assert reports._ypp(1200, 4100)["eligible"] is True
    assert "watch_hours_pct" not in reports._ypp(10, None)


def test_template_report_and_generate_without_ai(monkeypatch):
    snap = {"date": "2026-12-06", "channels": {"main": {
        "title": "Pytest Ch", "health_score": 70, "grade": "B", "subscribers": 7, "uploads_last_30_days": 2,
        "backlog_ready": 1, "held_for_review": 0, "ypp": {"subscribers_pct": 0.7},
        "recommendations": ["Upload more"]}},
        "pending_approvals": [{"id": "x"}], "costs": {"this_month_usd": 1.0, "budget": {"budget": 50}}}
    body = reports.template_report("daily", snap)
    assert "Pytest Ch" in body and "Upload more" in body and "approval" in body
    monkeypatch.setattr(reports, "snapshot", lambda kind, channel=None: snap)
    rep = reports.generate("daily", use_ai=False)
    assert rep["kind"] == "daily" and "Pytest Ch" in rep["body"]
    assert store.latest_report("daily")["id"] == rep["id"]
    with pytest.raises(ValueError):
        reports.generate("monthly", use_ai=False)


def test_generate_falls_back_when_claude_unavailable(monkeypatch):
    monkeypatch.setattr(reports, "snapshot", lambda kind, channel=None: {"date": "d", "channels": {}})
    ops_settings.save({"enabled": False})       # preflight fails -> template
    rep = reports.generate("weekly")
    assert rep["body"].startswith("# Weekly report")


def test_markdown_to_telegram_is_safe():
    out = reports.markdown_to_telegram("# Title\n**bold** <script> & *it*\n- item")
    assert "<b>Title</b>" in out and "<b>bold</b>" in out and "&lt;script&gt;" in out
    assert "<i>it</i>" in out and "• item" in out
    long = reports.markdown_to_telegram("**" + "x" * 5000 + "**", limit=100)
    assert long.count("<b>") == long.count("</b>") and "full report" in long


def test_spread_days():
    start = date(2026, 12, 7)  # Monday
    assert len(scheduler._spread_days(3, start, None)) == 3
    picks = scheduler._spread_days(3, start, "Thursday")
    assert any(d.weekday() == 3 for d in picks)
    assert len(scheduler._spread_days(9, start, None)) == 7


def test_plan_calendar_uses_backlog_first(tmp_path, monkeypatch):
    import channels
    import json
    roots = {"main": tmp_path / "m", "meditation": tmp_path / "med", "tutorial": tmp_path / "t"}
    for r in roots.values():
        r.mkdir()
    d = roots["meditation"] / "med_20261201_night_sky_60m"
    d.mkdir()
    (d / "video.mp4").write_bytes(b"x")
    (d / "seo.json").write_text(json.dumps({"title": "Night"}))
    monkeypatch.setattr(inventory, "pipeline_roots", lambda: roots)
    monkeypatch.setattr(channels, "resolve", lambda r: "UC_x" if r in ("main", "meditation") else None)
    monkeypatch.setattr(channels, "channel_title", lambda c: "T")
    monkeypatch.setattr(scheduler, "_best_day", lambda role: None)
    monkeypatch.setattr(tools, "schedules", lambda: {"main": {"enabled": False}, "meditation": {"enabled": True}})
    cal = scheduler.plan_calendar(7, start=date(2026, 12, 7))
    med = [s for s in cal["slots"] if s["channel"] == "meditation"]
    assert len(med) == 4 and med[0]["action"] == "publish_backlog" and med[0]["slug"] == d.name
    assert all(s["action"] == "make_new" for s in med[1:])
    assert any("auto-run is off" in n for n in cal["notes"])


def test_due_jobs():
    cfg = {**ops_settings.DEFAULTS}
    mon_8 = datetime(2026, 12, 7, 8, 5)
    jobs = scheduler.due_jobs(mon_8, state={}, cfg=cfg)
    assert "daily" in jobs and "watchdog" in jobs and "weekly" not in jobs
    mon_9 = datetime(2026, 12, 7, 9, 1)
    assert "weekly" in scheduler.due_jobs(mon_9, state={}, cfg=cfg)
    state = {"daily": "2026-12-07", "watchdog_at": "2026-12-07T08:00:00"}
    assert scheduler.due_jobs(mon_8, state=state, cfg=cfg) == []
    assert scheduler.due_jobs(datetime(2026, 12, 7, 7, 0), state={}, cfg=cfg) == ["watchdog"]
    assert scheduler.due_jobs(mon_8, state={}, cfg={**cfg, "enabled": False}) == []


def test_run_job_daily_and_mark(monkeypatch):
    sent = []
    monkeypatch.setattr(reports, "generate", lambda kind, channel=None, use_ai=True: store.save_report(
        kind, "pytest brief", "body"))
    monkeypatch.setattr(reports, "deliver", lambda rep: sent.append(rep["title"]) or True)
    events = []

    async def bc(ev):
        events.append(ev)
    rep = asyncio.run(scheduler.run_job("daily", bc))
    assert rep["title"] == "pytest brief" and sent == ["pytest brief"] and events[0]["type"] == "ops_report"
    now = datetime(2026, 12, 7, 8, 5)
    scheduler._mark("daily", now)
    import state_store
    assert state_store.load("ops_scheduler_state")["daily"] == "2026-12-07"


def test_report_tools_registered():
    tools.load_all()
    assert tools.REGISTRY["generate_report"].tier == "safe"
    assert tools.REGISTRY["earnings_status"].tier == "read"
    assert tools.REGISTRY["plan_calendar"].tier == "read"
