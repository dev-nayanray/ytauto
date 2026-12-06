"""Daily meditation schedule: several runs a day, weekdays, length and theme per run, catch-up and skips."""
from datetime import datetime

import pytest

from meditation import schedule as sch

THEMES = {"rain_sleep": {}, "deep_sleep": {}, "ocean_waves": {}, "quran_recitation": {}}


def cfg(**kw):
    base = {"enabled": True, "slots": [{"time": "02:30"}, {"time": "14:00", "days": [5, 6], "minutes": 180,
                                                            "theme": "rotate"}],
            "rotation": ["rain_sleep", "ocean_waves"]}
    base.update(kw)
    return sch.normalize(base, THEMES)


def test_normalize_validates_and_sorts():
    c = sch.normalize({"enabled": 1, "slots": [{"time": "9:05", "minutes": "60", "theme": "deep_sleep"},
                                               {"time": "01:00", "days": [6, 0, 0]}]}, THEMES)
    assert [s["time"] for s in c["slots"]] == ["01:00", "09:05"]
    assert c["slots"][0]["days"] == [0, 6] and c["slots"][0]["theme"] == "auto" and c["slots"][1]["minutes"] == 60.0
    assert c["upload"] is True and c["enabled"] is True
    for bad in ({"slots": [{"time": "25:00"}]}, {"slots": [{"time": "02:00"}, {"time": "02:00"}]},
                {"slots": [{"time": "02:00", "days": []}]}, {"slots": [{"time": "02:00", "minutes": 900}]},
                {"slots": [{"time": "02:00", "theme": "nope"}]}, {"slots": [{"time": f"0{i}:00"} for i in range(7)]}):
        with pytest.raises(ValueError):
            sch.normalize(bad, THEMES)


def test_the_old_one_a_day_format_still_works():
    c = sch.normalize({"enabled": True, "time": "02:30", "count": 2, "minutes": 90}, THEMES)
    assert [(s["time"], s["minutes"]) for s in c["slots"]] == [("02:30", 90.0), ("06:30", 90.0)]
    assert c["slots"][0]["days"] == sch.ALL_DAYS


def test_due_respects_weekdays_window_and_what_already_ran():
    c = cfg()
    sat = datetime(2026, 12, 5, 14, 10)                    # a Saturday
    assert [k for k, _ in sch.due(c, {}, sat)] == ["2026-12-05 02:30", "2026-12-05 14:00"]
    st = sch.record({}, "2026-12-05 02:30", "started")
    assert [k for k, _ in sch.due(c, st, sat)] == ["2026-12-05 14:00"]
    mon = datetime(2026, 12, 7, 14, 10)                    # Monday: the weekend-only slot does not run
    assert [k for k, _ in sch.due(c, {"fired": ["2026-12-07 02:30"]}, mon)] == []
    late = datetime(2026, 12, 7, 15, 0)                    # 12.5 h after 02:30: too late, it's expired
    assert sch.due(c, {}, late) == []
    assert "2026-12-07 02:30" in sch.expired(c, {"enabled_at": "2026-12-01T00:00:00"}, late)
    assert sch.due(cfg(enabled=False), {}, sat) == []


def test_slots_before_the_schedule_was_switched_on_are_not_skips():
    c = cfg()
    now = datetime(2026, 12, 7, 15, 0)
    assert sch.expired(c, {"enabled_at": "2026-12-07T14:00:00"}, now) == []


def test_rotation_walks_the_list_and_auto_lets_the_director_choose():
    c = cfg()
    rot = c["slots"][1]
    t1, st = sch.pick_theme(rot, c, {}, THEMES)
    t2, st = sch.pick_theme(rot, c, st, THEMES)
    t3, st = sch.pick_theme(rot, c, st, THEMES)
    assert (t1, t2, t3) == ("rain_sleep", "ocean_waves", "rain_sleep")
    assert sch.pick_theme(c["slots"][0], c, {}, THEMES)[0] is None
    every, _ = sch.pick_theme(rot, dict(c, rotation=[]), {"rotation_index": 3}, THEMES)
    assert every != "quran_recitation"


def test_next_runs_lists_upcoming_slots():
    c = cfg()
    runs = sch.next_runs(c, datetime(2026, 12, 4, 20, 0))   # Friday evening
    assert [r["at"] for r in runs[:3]] == ["2026-12-05T02:30", "2026-12-05T14:00", "2026-12-06T02:30"]
    assert runs[1]["day"] == "Sat" and runs[1]["minutes"] == 180
    assert sch.next_runs(cfg(enabled=False), datetime(2026, 12, 4)) == []


def test_routes_save_and_show_the_schedule(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from web import core, meditation as routes
    monkeypatch.setattr(core, "BASE", tmp_path)
    monkeypatch.setattr(routes, "_SCHED_STATE", tmp_path / "state.json")
    app = FastAPI()
    app.include_router(routes.router)
    c = TestClient(app)
    r = c.post("/api/meditation/schedule", json={"enabled": True, "upload": False,
                                                 "slots": [{"time": "03:00", "minutes": 120, "theme": "rotate"}],
                                                 "rotation": ["rain_sleep"]})
    assert r.status_code == 200 and r.json()["schedule"]["slots"][0]["minutes"] == 120
    got = c.get("/api/meditation/schedule").json()
    assert got["enabled"] and got["upload"] is False and len(got["next_runs"]) >= 1
    assert c.post("/api/meditation/schedule", json={"slots": [{"time": "99:00"}]}).status_code == 400


def test_ai_ops_can_still_change_the_meditation_schedule(monkeypatch, tmp_path):
    from ops import tools
    monkeypatch.setattr(tools, "_base", lambda: tmp_path)
    r = tools.update_schedule("meditation", enabled=True, time="04:15", count=2, minutes=90)
    assert r["ok"] and [s["time"] for s in r["schedule"]["slots"]] == ["04:15", "08:15"]
    assert r["schedule"]["slots"][0]["minutes"] == 90.0


def test_saving_the_main_schedule_keeps_the_meditation_schedule(monkeypatch, tmp_path):
    """Saving one schedule used to rewrite schedule.json and switch the other one off."""
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from web import core, meditation as med_routes, pipeline as main_routes
    monkeypatch.setattr(core, "BASE", tmp_path)
    monkeypatch.setattr(med_routes, "_SCHED_STATE", tmp_path / "state.json")
    monkeypatch.setattr(main_routes, "_SCHEDULE_FILE", tmp_path / "schedule.json")
    app = FastAPI()
    app.include_router(med_routes.router)
    app.include_router(main_routes.router)
    c = TestClient(app)
    assert c.post("/api/meditation/schedule", json={"enabled": True, "slots": [{"time": "00:30"}]}).status_code == 200
    assert c.post("/api/schedule", json={"time": "9:05", "count": 2, "enabled": True}).status_code == 200
    assert c.get("/api/meditation/schedule").json()["enabled"] is True          # still on
    assert c.get("/api/schedule").json() == {"time": "09:05", "count": 2, "enabled": True}
    assert c.post("/api/schedule", json={"enabled": False}).status_code == 200  # the switch alone
    assert c.get("/api/schedule").json()["time"] == "09:05"
    assert c.get("/api/meditation/schedule").json()["enabled"] is True
    assert c.post("/api/meditation/schedule", json={"enabled": True, "slots": [{"time": "01:00"}]}).status_code == 200
    assert c.get("/api/schedule").json()["enabled"] is False                     # the other way round too
    assert c.post("/api/schedule", json={"time": "25:00"}).status_code == 400


def test_schedule_switches_save_at_once():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "templates" / "index.html").read_text(encoding="utf-8")
    assert '@click="toggleMedSchedule()"' in html and '@click="toggleSchedule()"' in html
    assert "async toggleMedSchedule()" in html and "async toggleSchedule()" in html
    assert "medSched.enabled = !medSched.enabled; medSchedDirty = true\" role" not in html
