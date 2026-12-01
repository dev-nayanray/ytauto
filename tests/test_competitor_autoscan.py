"""Competitor Intelligence: automatic scan can be switched on/off and its interval changed."""
import asyncio
import json

import pytest


@pytest.fixture
def cs(monkeypatch):
    import channel_settings
    store = {"competitor_channel_ids": ["UC1"], "competitor_scan_enabled": True, "competitor_scan_interval_hours": 12}
    monkeypatch.setattr(channel_settings, "load", lambda: dict(store))
    monkeypatch.setattr(channel_settings, "save", lambda d: store.update(d))
    monkeypatch.setattr(channel_settings, "get", lambda k, default=None: store.get(k, default))
    from web import growth

    async def _nob(msg):
        return None
    monkeypatch.setattr(growth._core, "_broadcast", _nob)
    monkeypatch.setitem(growth._scan_state, "next_at", None)
    monkeypatch.setitem(growth._scan_state, "last_at", None)
    return store


class _Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


def test_switch_off_and_on_and_interval(cs):
    from web import growth
    r = asyncio.run(growth.set_auto_scan(_Req({"enabled": False})))
    assert json.loads(r.body)["enabled"] is False and cs["competitor_scan_enabled"] is False
    r = asyncio.run(growth.set_auto_scan(_Req({"enabled": True, "interval_hours": 6})))
    body = json.loads(r.body)
    assert body["enabled"] and body["interval_hours"] == 6
    asyncio.run(growth.set_auto_scan(_Req({"interval_hours": 9999})))
    assert cs["competitor_scan_interval_hours"] == 168                    # clamped to weekly
    bad = asyncio.run(growth.set_auto_scan(_Req({"interval_hours": "x"})))
    assert bad.status_code == 400


def _run_loop_once(monkeypatch, growth):
    """Run the scan loop for one iteration (no real sleeping)."""
    calls = []

    async def fake_task():
        calls.append(1)

    sleeps = {"n": 0}

    async def fake_sleep(sec):
        sleeps["n"] += 1
        if sleeps["n"] > 1:                      # first sleep = start-up delay, second ends the test
            raise asyncio.CancelledError

    monkeypatch.setattr(growth, "_competitor_scan_task", fake_task)
    monkeypatch.setattr(growth.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr("state_store.load", lambda *a, **k: {})
    try:
        asyncio.run(growth._competitor_scan_loop())
    except asyncio.CancelledError:
        pass                                     # the loop stops when its task is cancelled
    return calls


def test_loop_does_not_scan_when_switched_off(monkeypatch, cs):
    from web import growth
    cs["competitor_scan_enabled"] = False
    assert _run_loop_once(monkeypatch, growth) == []


def test_loop_scans_when_on_and_due(monkeypatch, cs):
    from web import growth
    assert _run_loop_once(monkeypatch, growth) == [1]


def test_loop_waits_for_the_interval_after_a_recent_scan(monkeypatch, cs):
    from datetime import datetime
    from web import growth
    growth._scan_state["last_at"] = datetime.now().isoformat(timespec="seconds")
    assert _run_loop_once(monkeypatch, growth) == []
