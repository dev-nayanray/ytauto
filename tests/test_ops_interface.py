"""AI Operations Manager — Phase 6: dashboard routes and the Telegram bridge."""
import asyncio

import pytest

from ops import manager, store, tools
from ops import telegram as ops_tg


@pytest.fixture(autouse=True)
def defaults():
    import state_store
    state_store.save("ops_settings", {"notify_telegram": False})
    state_store.save("ops_telegram_conversation", {})
    yield
    state_store.save("ops_settings", {})


@pytest.fixture
def client():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    import dashboard
    return TestClient(dashboard.app, client=("127.0.0.1", 5555))


@pytest.fixture
def approval_tool():
    ran = []

    @tools.register("pytest_iface_tool", "test", "approval", {"x": {"type": "integer"}},
                    summarize=lambda p: f"pytest thing {p.get('x')}")
    def _t(x: int = 0):
        ran.append(x)
        return {"ok": True}
    yield ran
    tools.REGISTRY.pop("pytest_iface_tool", None)


def test_routes_registered(client):
    import dashboard
    paths = {r.path for r in dashboard.app.routes}
    for p in ("/api/ops/status", "/api/ops/chat", "/api/ops/actions/{aid}/approve", "/api/ops/reports/generate",
              "/api/ops/health/run", "/api/ops/settings", "/api/ops/calendar", "/api/ops/scorecards"):
        assert p in paths


def test_settings_roundtrip_and_validation(client):
    r = client.post("/api/ops/settings", json={"autonomy": "suggest", "not_a_setting": 1})
    assert r.status_code == 200 and r.json()["settings"]["autonomy"] == "suggest"
    assert "not_a_setting" not in r.json()["settings"]
    assert client.post("/api/ops/settings", json={"autonomy": "x"}).status_code == 400
    d = client.get("/api/ops/settings").json()
    assert "start_pipeline" in d["approval_tools"] and "observe" in d["autonomy_levels"]


def test_chat_route(client, monkeypatch):
    seen = {}

    async def fake_chat(message, cid=None, source="", on_event=None, **kw):
        seen.update(message=message, source=source)
        await on_event({"type": "tool_start", "tool": "system_overview"})
        return {"conversation_id": "c1", "reply": "hi", "actions": [], "tool_calls": 1}
    monkeypatch.setattr(manager, "chat", fake_chat)
    r = client.post("/api/ops/chat", json={"message": "pytest hello"})
    assert r.status_code == 200 and r.json()["reply"] == "hi" and seen["source"] == "dashboard"
    assert client.post("/api/ops/chat", json={"message": "  "}).status_code == 400

    async def unavailable(*a, **k):
        raise manager.ManagerUnavailable("no credit")
    monkeypatch.setattr(manager, "chat", unavailable)
    r = client.post("/api/ops/chat", json={"message": "x"})
    assert r.status_code == 503 and r.json()["error"] == "no credit"


def test_approve_and_deny_routes(client, approval_tool):
    a = store.create_pending("pytest_iface_tool", {"x": 4})
    rows = client.get("/api/ops/actions").json()["actions"]
    assert any(x["id"] == a["id"] and x["summary"] == "pytest thing 4" for x in rows)
    r = client.post(f"/api/ops/actions/{a['id']}/approve")
    assert r.status_code == 200 and approval_tool == [4]
    assert client.post(f"/api/ops/actions/{a['id']}/approve").status_code == 400
    b = store.create_pending("pytest_iface_tool", {"x": 5})
    assert client.post(f"/api/ops/actions/{b['id']}/deny", json={}).json()["status"] == "denied"
    assert approval_tool == [4]


def test_report_routes(client, monkeypatch):
    from ops import reports
    monkeypatch.setattr(reports, "generate", lambda kind, channel=None, use_ai=True: store.save_report(
        kind, "pytest report", "# Hi", {"x": 1}))
    r = client.post("/api/ops/reports/generate", json={"kind": "daily"})
    assert r.status_code == 200 and "data" not in r.json()
    assert client.get(f"/api/ops/reports/{r.json()['id']}").json()["body"] == "# Hi"
    assert client.post("/api/ops/reports/generate", json={"kind": "yearly"}).status_code == 400
    assert client.get("/api/ops/reports/nope").status_code == 404


# ── Telegram ──────────────────────────────────────────────────────────────────

def test_is_ops_routing():
    assert ops_tg.is_ops("how are my channels?")
    assert ops_tg.is_ops("/m status") and ops_tg.is_ops("/brief@mybot")
    assert not ops_tg.is_ops("/run 2") and not ops_tg.is_ops("/approve slug") and not ops_tg.is_ops("")


def test_plain_message_goes_to_manager_and_keeps_conversation(monkeypatch):
    replies, posts, calls = [], [], []

    async def fake_chat(message, cid=None, source="", on_event=None):
        calls.append((message, cid, source))
        return {"conversation_id": "conv_tg", "reply": "**Fine**",
                "actions": [{"status": "queued", "action_id": "a1", "tool": "start_pipeline", "summary": "Start it"}],
                "tool_calls": 0}
    monkeypatch.setattr(manager, "chat", fake_chat)
    reply = lambda chat_id, text: replies.append(text)        # noqa: E731
    post = lambda method, **kw: posts.append((method, kw))    # noqa: E731
    assert asyncio.run(ops_tg.handle("how is it going", 42, reply, post))
    assert asyncio.run(ops_tg.handle("/m and now?", 42, reply, post))
    assert calls[0] == ("how is it going", None, "telegram") and calls[1][1] == "conv_tg"
    assert "<b>Fine</b>" in replies[0]
    buttons = [kw["json"]["reply_markup"] for m, kw in posts if m == "sendMessage"]
    assert buttons and buttons[0]["inline_keyboard"][0][0]["callback_data"] == "ops:approve:a1"
    asyncio.run(ops_tg.handle("/newchat", 42, reply, post))
    asyncio.run(ops_tg.handle("again", 42, reply, post))
    assert calls[-1][1] is None
    assert asyncio.run(ops_tg.handle("/run 2", 42, reply, post)) is False


def test_callback_buttons(approval_tool):
    posts = []
    post = lambda method, **kw: posts.append((method, kw))    # noqa: E731
    a = store.create_pending("pytest_iface_tool", {"x": 8})
    stranger = {"id": "cq1", "data": f"ops:approve:{a['id']}", "message": {"chat": {"id": 999}}}
    asyncio.run(ops_tg.handle_callback(stranger, "42", post))
    assert approval_tool == [] and store.get_pending(a["id"])["status"] == "pending"
    owner = {"id": "cq2", "data": f"ops:approve:{a['id']}",
             "message": {"chat": {"id": 42}, "message_id": 7, "text": "Approval needed"}}
    asyncio.run(ops_tg.handle_callback(owner, "42", post))
    assert approval_tool == [8] and store.get_pending(a["id"])["status"] == "executed"
    assert any(m == "editMessageText" for m, _ in posts)
    b = store.create_pending("pytest_iface_tool", {"x": 9})
    asyncio.run(ops_tg.handle_callback({"id": "cq3", "data": f"ops:deny:{b['id']}",
                                        "message": {"chat": {"id": 42}}}, "42", post))
    assert store.get_pending(b["id"])["status"] == "denied"


def test_dispatch_hands_plain_text_to_ops(monkeypatch):
    import telegram_commands as tc
    handled = []

    async def fake_handle(text, chat_id, reply, post):
        handled.append(text)
        return True
    monkeypatch.setattr(ops_tg, "handle", fake_handle)
    monkeypatch.setattr(tc, "_reply", lambda *a, **k: None)

    async def go():
        noop = lambda *a, **k: None   # noqa: E731
        await tc._dispatch("what should I post?", 42, noop, noop, noop, noop, noop, noop)
        await asyncio.sleep(0)
    asyncio.run(go())
    assert handled == ["what should I post?"]


def test_chunks_split_long_text():
    parts = ops_tg._chunks("line\n" * 2000, size=500)
    assert len(parts) > 5 and all(len(p) <= 500 for p in parts)
