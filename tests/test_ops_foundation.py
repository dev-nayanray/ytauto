"""AI Operations Manager — Phase 1: store, settings, inventory, tool registry, policy."""
import asyncio
import json

import pytest

from ops import actions, inventory, settings as ops_settings, store, tools


@pytest.fixture(autouse=True)
def fresh_ops_settings():
    import state_store
    state_store.save("ops_settings", {})
    yield
    state_store.save("ops_settings", {})


@pytest.fixture
def dummy_tools():
    calls = []

    @tools.register("pytest_safe_tool", "test", "safe", {"x": {"type": "integer"}})
    def _safe(x: int = 0):
        calls.append(("safe", x))
        return {"ok": True, "x": x}

    @tools.register("pytest_approval_tool", "test", "approval", {"x": {"type": "integer"}}, ["x"],
                    summarize=lambda p: f"do thing {p.get('x')}")
    async def _appr(x: int):
        calls.append(("approval", x))
        return {"ok": True, "x": x}

    yield calls
    tools.REGISTRY.pop("pytest_safe_tool", None)
    tools.REGISTRY.pop("pytest_approval_tool", None)


def run(coro):
    return asyncio.run(coro)


def test_registry_has_tiers_and_no_destructive_tools():
    tools.load_all()
    assert tools.REGISTRY["system_overview"].tier == "read"
    assert tools.REGISTRY["start_pipeline"].tier == "approval"
    assert tools.REGISTRY["approve_video"].tier == "approval"
    for bad in ("delete_video", "disconnect_channel", "set_api_key"):
        assert bad not in tools.REGISTRY
    defs = tools.claude_tool_defs()
    assert [d["name"] for d in defs] == sorted(d["name"] for d in defs)
    for d in defs:
        assert d["input_schema"]["type"] == "object"


def test_policy_matrix():
    t_read, t_safe, t_appr = (tools.Tool("a", "", {}, tier, lambda: None) for tier in ("read", "safe", "approval"))
    expect = {
        "observe": ("run", "refuse", "refuse"),
        "suggest": ("run", "queue", "queue"),
        "approve": ("run", "run", "queue"),
        "autopilot": ("run", "run", "queue"),
    }
    for level, (r, s, a) in expect.items():
        cfg = {**ops_settings.DEFAULTS, "autonomy": level}
        assert (actions.decide(t_read, cfg), actions.decide(t_safe, cfg), actions.decide(t_appr, cfg)) == (r, s, a)
    cfg = {**ops_settings.DEFAULTS, "autonomy": "autopilot", "autopilot_allow": ["a"]}
    assert actions.decide(t_appr, cfg) == "run"


def test_safe_tool_runs_and_is_audited(dummy_tools):
    out = run(actions.invoke("pytest_safe_tool", {"x": 3}, conversation_id="pytest_c"))
    assert out["status"] == "ok" and dummy_tools == [("safe", 3)]
    assert any(a["tool"] == "pytest_safe_tool" and a["outcome"] == "ok" for a in store.list_audit(20))


def test_approval_flow_queue_dedupe_approve(dummy_tools):
    out = run(actions.invoke("pytest_approval_tool", {"x": 7}))
    assert out["status"] == "queued" and dummy_tools == []
    again = run(actions.invoke("pytest_approval_tool", {"x": 7}))
    assert again["already_pending"] and again["action_id"] == out["action_id"]
    res = run(actions.approve(out["action_id"]))
    assert res["status"] == "ok" and dummy_tools == [("approval", 7)]
    assert store.get_pending(out["action_id"])["status"] == "executed"
    # cannot run twice
    assert run(actions.approve(out["action_id"]))["status"] == "error"


def test_deny_and_observe(dummy_tools):
    out = run(actions.invoke("pytest_approval_tool", {"x": 9}))
    assert actions.deny(out["action_id"])["status"] == "denied"
    assert run(actions.approve(out["action_id"]))["status"] == "error"
    ops_settings.save({"autonomy": "observe"})
    assert run(actions.invoke("pytest_safe_tool", {"x": 1}))["status"] == "refused"
    assert dummy_tools == []


def test_missing_required_param(dummy_tools):
    ops_settings.save({"autonomy": "autopilot", "autopilot_allow": ["pytest_approval_tool"]})
    out = run(actions.invoke("pytest_approval_tool", {}))
    assert out["status"] == "error" and "missing" in out["error"]


def test_settings_validation():
    with pytest.raises(ValueError):
        ops_settings.save({"autonomy": "yolo"})
    with pytest.raises(ValueError):
        ops_settings.save({"daily_brief": {"time": "25:00"}})
    s = ops_settings.save({"autonomy": "suggest"})
    assert s["autonomy"] == "suggest" and s["daily_brief"]["time"] == "08:00"


def test_conversation_store_roundtrip():
    cid = store.create_conversation("pytest chat")
    store.append_message(cid, "user", "hello")
    store.append_message(cid, "assistant", [{"type": "text", "text": "hi"}])
    msgs = store.get_messages(cid)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"][0]["text"] == "hi"
    store.delete_conversation(cid)
    assert store.get_conversation(cid) is None


def _make_video(root, slug, **files):
    d = root / slug
    d.mkdir(parents=True)
    for name, content in files.items():
        (d / name.replace("__", ".")).write_text(content, encoding="utf-8")
    return d


def test_inventory_statuses(tmp_path, monkeypatch):
    main, med, tut = tmp_path / "main", tmp_path / "med", tmp_path / "tut"
    _make_video(main, "pytest_ready", video__mp4="x", seo__json=json.dumps({"title": "T", "tags": ["a"]}))
    _make_video(main, "pytest_held", video__mp4="x", seo__json="{}",
                held_for_review__json=json.dumps({"reasons": ["low"], "quality_score": 40}))
    _make_video(med, "med_pytest_pub", video__mp4="x", seo__json=json.dumps({"title": "M", "theme": "rain"}),
                uploaded__txt="vid123")
    _make_video(med, "not_a_med_dir", video__mp4="x")
    _make_video(tut, "pytest_rej", video__mp4="x", seo__json="{}", rejected__json="{}")
    monkeypatch.setattr(inventory, "pipeline_roots", lambda: {"main": main, "meditation": med, "tutorial": tut})
    vids = {v["slug"]: v for v in inventory.list_videos()}
    assert set(vids) == {"pytest_ready", "pytest_held", "med_pytest_pub", "pytest_rej"}
    assert vids["pytest_ready"]["status"] == "ready"
    assert vids["pytest_held"]["status"] == "held" and vids["pytest_held"]["held_reason"] == ["low"]
    assert vids["med_pytest_pub"]["status"] == "published" and vids["med_pytest_pub"]["video_id"] == "vid123"
    assert vids["pytest_rej"]["status"] == "rejected"
    assert inventory.find("../etc") is None
    assert inventory.counts()["main"]["total"] == 2


def test_update_schedule_merges_without_losing_other_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_base", lambda: tmp_path)
    (tmp_path / "schedule.json").write_text(json.dumps({"enabled": True, "time": "09:00", "count": 1,
                                                        "meditation": {"enabled": True, "time": "02:30"}}))
    out = tools.update_schedule("main", time="10:15", count=2)
    assert out["ok"]
    cfg = json.loads((tmp_path / "schedule.json").read_text())
    assert cfg["time"] == "10:15" and cfg["count"] == 2 and cfg["meditation"]["time"] == "02:30"
    assert tools.update_schedule("meditation", time="7pm")["ok"] is False


def test_add_keywords_respects_content_policy(monkeypatch):
    import keywords_queue
    added = []
    monkeypatch.setattr(keywords_queue, "add_keywords", lambda kws, added_by="": added.extend(kws) or len(kws))
    out = tools.add_keywords(["pytest ai tools for beginners", "  "])
    assert out["added"] == 1 and added == ["pytest ai tools for beginners"]
