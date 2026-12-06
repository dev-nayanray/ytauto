"""AI spend guard: on/off switches, daily limits that pause a feature, and the SDK-level block."""
from datetime import datetime, timezone

import pytest

import ai_guard


@pytest.fixture
def guard(monkeypatch):
    store = {}
    import state_store
    monkeypatch.setattr(state_store, "load", lambda key, default=None, **kw: store.get(key, default))
    monkeypatch.setattr(state_store, "save", lambda key, value, **kw: store.__setitem__(key, value))
    log = []
    import cost_tracker
    monkeypatch.setattr(cost_tracker, "get_all", lambda: list(log))
    alerts = []
    monkeypatch.setattr(ai_guard, "_alert", lambda f, s, c: alerts.append((f, s, c)))
    return store, log, alerts


def _entry(stage, cost, today=True):
    ts = datetime.now(timezone.utc).isoformat() if today else "2020-01-01T00:00:00"
    return {"stage": stage, "cost_usd": cost, "timestamp": ts}


@pytest.mark.parametrize("stage,feature", [
    ("meditation_research", "meditation_director"), ("meditation_vision", "meditation_vision"),
    ("meditation_script_review", "meditation_director"), ("tutorial_plan", "tutorial_planner"),
    ("channel_seo_analyze", "channel_seo_ai"), ("ops_report_daily", "ops_manager"),
    ("competitor_analysis", "competitor_intelligence"), ("script_outline", "script_intelligence"),
    ("script", "script_intelligence"), ("seo", "seo_engine"), ("title_gen", "title_ai"),
    ("growth_intelligence_ask", "growth_intelligence"), ("preflight", None)])
def test_every_logged_stage_belongs_to_its_feature(stage, feature):
    assert ai_guard.feature_for_stage(stage) == feature


def test_background_features_get_a_default_daily_limit(guard):
    data = ai_guard.load()
    assert data["master"] is True
    assert data["features"]["competitor_intelligence"]["daily_cap_usd"] == 0.25
    assert data["features"]["meditation_director"]["daily_cap_usd"] is None
    assert all(f["enabled"] for f in data["features"].values())


def test_switching_a_feature_off_blocks_it(guard):
    assert ai_guard.check("tutorial_planner") == (True, "ok")
    ai_guard.set_feature("tutorial_planner", enabled=False)
    ok, why = ai_guard.check(stage="tutorial_plan")
    assert not ok and "switched off" in why
    ai_guard.set_feature("tutorial_planner", enabled=True)
    assert ai_guard.check("tutorial_planner")[0]


def test_going_over_the_daily_limit_pauses_until_tomorrow_with_one_alert(guard):
    store, log, alerts = guard
    log += [_entry("competitor_analysis", 0.20), _entry("competitor_analysis", 0.10),
            _entry("competitor_analysis", 5.0, today=False)]
    ok, why = ai_guard.check("competitor_intelligence")
    assert not ok and "daily limit" in why and len(alerts) == 1
    ok, why = ai_guard.check("competitor_intelligence")        # stays paused; no second alert
    assert not ok and "paused for today" in why and len(alerts) == 1
    ai_guard.set_feature("competitor_intelligence", daily_cap_usd=1.0)   # a new limit lifts the pause
    assert ai_guard.check("competitor_intelligence")[0]
    ai_guard.set_feature("competitor_intelligence", daily_cap_usd=None)  # no limit at all
    assert ai_guard.load()["features"]["competitor_intelligence"]["daily_cap_usd"] is None


def test_master_switch_blocks_everything(guard):
    ai_guard.set_master(False)
    assert not ai_guard.check("meditation_director")[0]
    assert "master" in ai_guard.check(stage="tutorial_plan")[1]
    ai_guard.set_master(True)
    assert ai_guard.check("meditation_director")[0]


def test_bad_settings_are_refused(guard):
    with pytest.raises(ValueError):
        ai_guard.set_feature("nope", enabled=False)
    with pytest.raises(ValueError):
        ai_guard.set_feature("tutorial_planner", daily_cap_usd=-1)


def test_report_lists_real_spend_per_feature(guard):
    store, log, alerts = guard
    log += [_entry("tutorial_plan", 0.44), _entry("tutorial_plan", 0.40, today=False), _entry("preflight", 0.001)]
    rep = ai_guard.report()
    top = rep["features"][0]
    assert top["key"] == "tutorial_planner" and top["total"] == 0.84 and top["today"] == 0.44
    assert top["calls"] == 2 and top["stages"] == {"tutorial_plan": 0.84}
    assert rep["other"]["total"] == 0.001 and rep["total"] == 0.841


def test_the_sdk_itself_refuses_a_blocked_feature(guard, monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    from anthropic.resources.messages.messages import Messages
    sent = []

    def fake_create(self, *a, **k):
        sent.append(k)
        return "answer"
    monkeypatch.setattr(Messages, "create", fake_create)
    assert ai_guard.install()
    assert getattr(Messages.create, "__ai_guard__", False)
    client = anthropic.Anthropic(api_key="x")
    assert client.messages.create(model="m") == "answer"          # allowed: goes through
    ai_guard.set_master(False)
    with pytest.raises(anthropic.APIConnectionError) as exc:      # what every feature already handles
        client.messages.create(model="m")
    assert isinstance(exc.value, ai_guard.AIDisabled) and "master switch" in str(exc.value)
    assert len(sent) == 1
    token = ai_guard.current_stage.set("tutorial_plan")
    ai_guard.set_master(True)
    ai_guard.set_feature("tutorial_planner", enabled=False)
    with pytest.raises(ai_guard.AIDisabled):
        client.messages.create(model="m")
    ai_guard.current_stage.reset(token)


def test_callers_are_mapped_to_their_feature():
    assert ai_guard.feature_for_caller("meditation/footage.py") == "meditation_vision"
    assert ai_guard.feature_for_caller("ops/manager.py") == "ops_manager"
    assert ai_guard.feature_for_caller("competitor.py") == "competitor_intelligence"
    assert ai_guard.feature_for_caller("dashboard.py") is None


def test_routes_switch_features_and_validate(guard):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from web import ai_guard as routes
    app = FastAPI()
    app.include_router(routes.router)
    c = TestClient(app)
    assert c.get("/api/ai-guard").json()["master"] is True
    r = c.post("/api/ai-guard/feature", json={"key": "tutorial_planner", "enabled": False, "daily_cap_usd": 1.5})
    row = next(f for f in r.json()["features"] if f["key"] == "tutorial_planner")
    assert row["enabled"] is False and row["daily_cap_usd"] == 1.5
    assert c.post("/api/ai-guard/feature", json={"key": "nope", "enabled": False}).status_code == 400
    assert c.post("/api/ai-guard/feature", json={"key": "tutorial_planner", "daily_cap_usd": -2}).status_code == 400
    assert c.post("/api/ai-guard/master", json={"enabled": False}).json()["master"] is False


def test_switched_off_meditation_falls_back_without_calling_claude(guard, monkeypatch):
    import config
    from meditation import director
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-test")
    assert director.claude_status()[0]
    ai_guard.set_feature("meditation_director", enabled=False)
    ok, why = director.claude_status()
    assert not ok and "switched off" in why


def test_switched_off_tutorial_planner_refuses_in_claude_json(guard, monkeypatch):
    import claude_json
    import config
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-test")
    ai_guard.set_feature("tutorial_planner", enabled=False)
    with pytest.raises(claude_json.ClaudeUnavailable) as exc:
        claude_json.ask_json({}, "p", "tutorial_plan")
    assert "AI switches" in str(exc.value)
