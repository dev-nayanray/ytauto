"""AI Operations Manager — Phase 7: end-to-end flows and safety invariants."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from ops import actions, manager, reports, scheduler, store, tools, watchdog
from ops import settings as ops_settings


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    import state_store
    state_store.save("ops_settings", {"notify_telegram": False})
    state_store.save("ops_notes", [])
    monkeypatch.setattr(manager, "month_spend", lambda: 0.0)
    yield
    state_store.save("ops_settings", {})


class _Block(dict):
    def to_dict(self):
        return dict(self)


def _resp(blocks, stop="end_turn"):
    return SimpleNamespace(content=[_Block(b) for b in blocks], stop_reason=stop, model="claude-opus-5-5",
                           usage=SimpleNamespace(input_tokens=10, output_tokens=5,
                                                 cache_creation_input_tokens=0, cache_read_input_tokens=0))


# ── Safety invariants ─────────────────────────────────────────────────────────

def test_every_tool_schema_is_strict_and_valid():
    tools.load_all()
    for name, t in tools.REGISTRY.items():
        if name.startswith("pytest_"):
            continue
        s = t.input_schema
        assert s["type"] == "object" and s.get("additionalProperties") is False, name
        for req in s.get("required", []):
            assert req in s["properties"], f"{name}: required {req} not in properties"
        for prop, spec in s["properties"].items():
            assert "type" in spec, f"{name}.{prop} has no type"
        assert t.tier in tools.TIERS and len(t.description) > 20, name
        json.dumps(s)


def test_approval_tools_have_human_summaries_and_mutating_tools_are_not_read():
    tools.load_all()
    for name, t in tools.REGISTRY.items():
        if t.tier == "approval" and not name.startswith("pytest_"):
            assert t.summarize is not None, f"{name} needs a human-readable approval summary"
    mutating = {"start_pipeline", "stop_pipeline", "approve_video", "reject_video", "regenerate_thumbnail",
                "update_schedule"}
    for name in mutating:
        assert tools.REGISTRY[name].tier == "approval", name


def test_no_destructive_capability_is_exposed():
    tools.load_all()
    banned = ("delete", "remove", "disconnect", "api_key", "secret", "token", "revoke", "drop")
    for name in tools.REGISTRY:
        assert not any(b in name for b in banned), name


def test_system_prompt_and_tools_are_stable_for_caching():
    a = manager._system_blocks(ops_settings.load())
    b = manager._system_blocks(ops_settings.load())
    assert a == b
    text = a[0]["text"]
    assert "{" not in text and "202" not in text           # no unformatted fields, no dates baked in
    assert manager._tool_defs() == manager._tool_defs()


def test_path_traversal_is_refused():
    assert tools.get_video("../../etc")["error"]
    out = asyncio.run(tools.approve_video("..\\..\\windows"))
    assert out["ok"] is False


# ── End-to-end ────────────────────────────────────────────────────────────────

def test_chat_to_approval_to_execution(monkeypatch):
    """Owner asks → manager proposes an approval-tier action → owner approves on the dashboard → it runs."""
    ran = []

    async def fake_start(**kw):
        ran.append(kw)
        return {"ok": True, "status": "started"}
    monkeypatch.setattr(tools.REGISTRY["start_pipeline"], "handler", fake_start)
    script = [
        _resp([{"type": "tool_use", "id": "t1", "name": "system_overview", "input": {}},
               {"type": "tool_use", "id": "t2", "name": "start_pipeline",
                "input": {"pipeline": "main", "count": 2}}], "tool_use"),
        _resp([{"type": "text", "text": "I queued 2 videos for your approval."}]),
    ]
    monkeypatch.setattr(tools.REGISTRY["system_overview"], "handler", lambda: {"ok": True, "health": "fine"})
    monkeypatch.setattr(manager, "_create", lambda messages, cfg: script.pop(0))
    out = asyncio.run(manager.chat("pytest make two videos"))
    assert ran == [] and out["tool_calls"] == 2
    queued = [a for a in out["actions"] if a["status"] == "queued"]
    assert len(queued) == 1 and "Start the main pipeline" in queued[0]["summary"]

    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    import dashboard
    client = TestClient(dashboard.app, client=("127.0.0.1", 5555))
    r = client.post(f"/api/ops/actions/{queued[0]['action_id']}/approve")
    assert r.status_code == 200 and ran == [{"pipeline": "main", "count": 2}]
    audit = store.list_audit(20)
    assert any(a["tool"] == "start_pipeline" and a["outcome"] == "queued" for a in audit)
    assert any(a["tool"] == "start_pipeline" and a["outcome"] == "ok" and a["actor"] == "human" for a in audit)


def test_autopilot_runs_only_allow_listed(monkeypatch):
    ran = []

    async def fake_stop(**kw):
        ran.append(kw)
        return {"ok": True}
    monkeypatch.setattr(tools.REGISTRY["stop_pipeline"], "handler", fake_stop)
    ops_settings.save({"autonomy": "autopilot", "autopilot_allow": ["stop_pipeline"]})
    assert asyncio.run(actions.invoke("stop_pipeline", {"pipeline": "meditation"}))["status"] == "ok"
    out = asyncio.run(actions.invoke("update_schedule", {"pipeline": "main", "time": "10:00"}))
    assert out["status"] == "queued" and ran == [{"pipeline": "meditation"}]
    store.set_action_status(out["action_id"], "denied")


def test_scheduled_brief_includes_watchdog_findings(monkeypatch):
    monkeypatch.setattr(watchdog, "run_checks", lambda: [watchdog._f("pytest_disk", "warning", "Disk low", "2 GB")])
    monkeypatch.setattr(reports, "_roles", lambda: [])
    snap = reports.snapshot("daily")
    assert snap["health_findings"][0]["title"] == "Disk low"
    rep = reports.generate("daily", use_ai=False)
    assert "Disk low" in rep["body"]
    sent = []
    monkeypatch.setattr(reports, "deliver", lambda r: sent.append(r["id"]) or True)
    monkeypatch.setattr(reports, "generate", lambda kind, channel=None, use_ai=True: rep)
    asyncio.run(scheduler.run_job("daily"))
    assert sent == [rep["id"]]


def test_expired_actions_cannot_be_approved(monkeypatch):
    a = store.create_pending("start_pipeline", {"pipeline": "main"})
    import db
    with db.get_conn() as conn:
        conn.execute("UPDATE ops_pending_actions SET created_at='2000-01-01T00:00:00+00:00' WHERE id=?", (a["id"],))
    assert store.expire_old_actions(72) >= 1
    out = asyncio.run(actions.approve(a["id"]))
    assert out["status"] == "error" and "expired" in out["error"]


def test_concurrent_approvals_run_once(monkeypatch):
    ran = []

    async def slow(**kw):
        await asyncio.sleep(0.01)
        ran.append(1)
        return {"ok": True}
    monkeypatch.setattr(tools.REGISTRY["stop_pipeline"], "handler", slow)
    a = store.create_pending("stop_pipeline", {"pipeline": "main"})

    async def both():
        return await asyncio.gather(actions.approve(a["id"]), actions.approve(a["id"]))
    results = asyncio.run(both())
    assert sorted(r["status"] for r in results) == ["error", "ok"] and ran == [1]
