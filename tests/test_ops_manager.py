"""AI Operations Manager — Phase 2: the conversational tool loop (Claude fully mocked)."""
import asyncio
from types import SimpleNamespace

import pytest

from ops import manager, store, tools
from ops import settings as ops_settings


class _Block(dict):
    def to_dict(self):
        return dict(self)


def _resp(blocks, stop="end_turn"):
    return SimpleNamespace(content=[_Block(b) for b in blocks], stop_reason=stop, model="claude-opus-5-5",
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                                                 cache_creation_input_tokens=0, cache_read_input_tokens=0))


@pytest.fixture(autouse=True)
def ops_defaults(monkeypatch):
    import state_store
    state_store.save("ops_settings", {"notify_telegram": False})
    state_store.save("ops_notes", [])
    monkeypatch.setattr(manager, "month_spend", lambda: 0.0)
    yield
    state_store.save("ops_settings", {})


@pytest.fixture
def scripted(monkeypatch):
    """Replace the Claude call with a scripted list of responses; record what was sent."""
    sent = []
    script = []

    def fake_create(messages, cfg):
        sent.append([dict(m) for m in messages])
        return script.pop(0)
    monkeypatch.setattr(manager, "_create", fake_create)
    return script, sent


def run(coro):
    return asyncio.run(coro)


def test_plain_answer_is_stored(scripted):
    script, sent = scripted
    script.append(_resp([{"type": "text", "text": "All good."}]))
    out = run(manager.chat("pytest how are we?"))
    assert out["reply"] == "All good." and out["tool_calls"] == 0
    msgs = store.get_messages(out["conversation_id"])
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    # per-turn context rides in the user message, not the system prompt
    assert msgs[0]["content"][0]["text"].startswith("<context>")
    assert manager.transcript(out["conversation_id"])[0] == {
        "role": "user", "text": "pytest how are we?", "images": [], "voice": False, "at": msgs[0]["created_at"]}


def test_tool_loop_runs_read_tool_and_returns_result(scripted, monkeypatch):
    script, sent = scripted
    monkeypatch.setattr(tools.REGISTRY["costs_and_budget"], "handler", lambda: {"spent": 1.5})
    script.append(_resp([{"type": "tool_use", "id": "tu_1", "name": "costs_and_budget", "input": {}}], "tool_use"))
    script.append(_resp([{"type": "text", "text": "You spent $1.50."}]))
    out = run(manager.chat("pytest spend?"))
    assert out["reply"] == "You spent $1.50." and out["tool_calls"] == 1
    tr = sent[1][-1]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "tu_1" and "1.5" in tr["content"]
    # history sent on the second call is the first call's history plus appended turns (append-only)
    assert sent[1][: len(sent[0])] == sent[0]


def test_approval_tool_is_queued_not_run(scripted, monkeypatch):
    script, _ = scripted
    ran = []

    async def fake_start(**kw):
        ran.append(kw)
        return {"ok": True}
    monkeypatch.setattr(tools.REGISTRY["start_pipeline"], "handler", fake_start)
    script.append(_resp([{"type": "tool_use", "id": "tu_9", "name": "start_pipeline",
                          "input": {"pipeline": "meditation", "count": 1}}], "tool_use"))
    script.append(_resp([{"type": "text", "text": "Queued for your approval."}]))
    out = run(manager.chat("pytest make a meditation video"))
    assert ran == []
    assert out["actions"][0]["status"] == "queued"
    aid = out["actions"][0]["action_id"]
    assert store.get_pending(aid)["tool"] == "start_pipeline"
    store.set_action_status(aid, "denied")


def test_tool_error_is_reported_to_claude(scripted, monkeypatch):
    script, sent = scripted

    def boom():
        raise RuntimeError("db locked")
    monkeypatch.setattr(tools.REGISTRY["engine_health"], "handler", boom)
    script.append(_resp([{"type": "tool_use", "id": "tu_2", "name": "engine_health", "input": {}}], "tool_use"))
    script.append(_resp([{"type": "text", "text": "Engine health is unavailable."}]))
    run(manager.chat("pytest engines?"))
    tr = sent[1][-1]["content"][0]
    assert tr.get("is_error") is True and "db locked" in tr["content"]


def test_conversation_continues(scripted):
    script, sent = scripted
    script.append(_resp([{"type": "text", "text": "one"}]))
    script.append(_resp([{"type": "text", "text": "two"}]))
    first = run(manager.chat("pytest first"))
    second = run(manager.chat("pytest second", first["conversation_id"]))
    assert second["conversation_id"] == first["conversation_id"]
    assert len(sent[1]) == 3 and sent[1][:2] == sent[0] + [sent[1][1]]


def test_refusal_and_max_tokens(scripted):
    script, _ = scripted
    script.append(_resp([], "refusal"))
    assert "can't help" in run(manager.chat("pytest x"))["reply"]
    script.append(_resp([{"type": "text", "text": "partial"}], "max_tokens"))
    assert "cut off" in run(manager.chat("pytest y"))["reply"]


def test_budget_guard_blocks(monkeypatch):
    ops_settings.save({"monthly_budget_usd": 2.0})
    monkeypatch.setattr(manager, "month_spend", lambda: 2.5)
    with pytest.raises(manager.ManagerUnavailable, match="monthly budget"):
        run(manager.chat("pytest hi"))


def test_disabled_and_missing_key(monkeypatch):
    ops_settings.save({"enabled": False})
    assert manager.preflight()[0] is False
    ops_settings.save({"enabled": True})
    import config
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    ok, why = manager.preflight()
    assert not ok and "ANTHROPIC_API_KEY" in why


def test_request_shape(monkeypatch):
    captured = {}

    class FakeMessages:
        def create(self, **kw):
            captured.update(kw)
            return _resp([{"type": "text", "text": "ok"}])

    monkeypatch.setattr(manager, "_client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages())))
    manager._create([{"role": "user", "content": "hi"}], ops_settings.load())
    assert captured["model"] == "claude-opus-5-5"
    assert captured["fallbacks"] == "default" and captured["betas"] == manager.BETAS
    assert "thinking" not in captured and "tool_choice" not in captured
    assert captured["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert captured["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    # stable tool list across calls (prompt cache + preserved thinking)
    first = [t["name"] for t in captured["tools"]]
    manager._create([{"role": "user", "content": "hi"}], ops_settings.load())
    assert [t["name"] for t in captured["tools"]] == first
