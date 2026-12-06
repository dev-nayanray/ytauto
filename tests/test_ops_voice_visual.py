"""AI Manager voice + visual interface: providers, safety gates, images, streaming, home data, page."""
import asyncio
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ops import actions, manager, store, tools, voice, watchdog
from ops import settings as ops_settings


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    import state_store
    state_store.save("ops_settings", {"notify_telegram": False})
    state_store.save("ops_notes", [])
    monkeypatch.setattr(manager, "month_spend", lambda: 0.0)
    yield
    state_store.save("ops_settings", {})


@pytest.fixture
def client():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    import dashboard
    return TestClient(dashboard.app, client=("127.0.0.1", 5555))


class _Block(dict):
    def to_dict(self):
        return dict(self)


def _resp(blocks, stop="end_turn"):
    return SimpleNamespace(content=[_Block(b) for b in blocks], stop_reason=stop, model="claude-opus-5-5",
                           usage=SimpleNamespace(input_tokens=10, output_tokens=5,
                                                 cache_creation_input_tokens=0, cache_read_input_tokens=0))


def _png(w=40, h=30) -> str:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (200, 30, 30, 128)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


# ── Voice providers ───────────────────────────────────────────────────────────

def test_auto_provider_prefers_free_ones_and_explains_missing(monkeypatch):
    monkeypatch.setattr(voice, "stt_available", lambda p: (p == "openai", "" if p == "openai" else "not installed"))
    assert voice.resolve_stt("auto") == "openai"
    with pytest.raises(voice.VoiceError, match="not installed"):
        voice.resolve_stt("whisper_local")
    monkeypatch.setattr(voice, "tts_available", lambda p: (True, ""))
    assert voice.resolve_tts("auto") == "edge"


def test_status_never_leaks_key_values(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-pytest-secret-value")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-pytest-secret-value")
    text = json.dumps(voice.status())
    assert "pytest-secret" not in text
    assert any(p["id"] == "openai" and p["available"] for p in voice.status()["stt"])


def test_transcript_confidence_marks_unclear_speech(monkeypatch):
    monkeypatch.setattr(voice, "resolve_stt", lambda choice=None: "whisper_local")
    results = iter([
        {"text": "start the main pipeline", "language": "en", "confidence": 0.82, "no_speech": 0.02},
        {"text": "stat the mane pipe", "language": "en", "confidence": 0.31, "no_speech": 0.05},
        {"text": "", "language": "en", "confidence": 0.0, "no_speech": 0.9},
    ])
    monkeypatch.setattr(voice, "_stt_whisper_local", lambda path, cfg: next(results))
    clear = voice.transcribe(b"x" * 100, "audio/webm")
    shaky = voice.transcribe(b"x" * 100, "audio/webm")
    empty = voice.transcribe(b"x" * 100, "audio/webm")
    assert clear["uncertain"] is False and clear["provider"] == "whisper_local"
    assert shaky["uncertain"] is True and "31%" in shaky["reason"]
    assert empty["uncertain"] is True and empty["reason"]
    with pytest.raises(voice.VoiceError):
        voice.transcribe(b"", "audio/webm")


def test_interim_caption_never_waits(monkeypatch):
    assert voice._RUN_LOCK.acquire()
    try:
        out = voice.transcribe(b"x" * 10, "audio/webm", interim=True)
    finally:
        voice._RUN_LOCK.release()
    assert out["busy"] is True and out["text"] == ""


def test_confidence_from_whisper_segments():
    conf, no_speech = voice._confidence([{"start": 0, "end": 2, "avg_logprob": -0.1, "no_speech_prob": 0.01},
                                         {"start": 2, "end": 3, "avg_logprob": -2.0, "no_speech_prob": 0.2}])
    assert 0.6 < conf < 0.7 and no_speech == 0.2
    assert voice._confidence([]) == (0.0, 1.0)


def test_speakable_text_and_language_voice():
    t = voice.speakable("## Headline\n- **7** subscribers\nSee [Account](http://x/y) and `code` https://youtu.be/abc")
    assert "#" not in t and "**" not in t and "http" not in t and "Account" in t and "7 subscribers" in t
    cfg = ops_settings.load()["voice"]
    assert voice._voice_for("আমার চ্যানেল", cfg).startswith("bn-")
    assert voice._voice_for("my channel", cfg) == cfg["tts_voice"]


def test_voice_settings_are_validated():
    with pytest.raises(ValueError, match="voice.stt"):
        ops_settings.save({"voice": {"stt": "magic"}})
    with pytest.raises(ValueError, match="min_confidence"):
        ops_settings.save({"voice": {"min_confidence": 3}})
    saved = ops_settings.save({"voice": {"tts": "edge", "whisper_model": "small"}})
    assert saved["voice"]["whisper_model"] == "small" and saved["voice"]["stt"] == "auto"


def test_voice_routes(client, monkeypatch):
    monkeypatch.setattr(voice, "transcribe", lambda audio, mime, interim=False: {
        "text": "hello", "confidence": 0.9, "uncertain": False, "reason": "", "provider": "whisper_local",
        "got": len(audio), "mime": mime})
    r = client.post("/api/ops/voice/transcribe", content=b"abc", headers={"content-type": "audio/webm"})
    assert r.status_code == 200 and r.json()["text"] == "hello" and r.json()["got"] == 3
    assert client.post("/api/ops/voice/transcribe", content=b"abc",
                       headers={"content-type": "text/plain"}).status_code == 415
    monkeypatch.setattr(voice, "synthesize", lambda text: (b"ID3fake", "audio/mpeg", "edge"))
    r = client.post("/api/ops/voice/speak", json={"text": "hi"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content == b"ID3fake"
    assert client.post("/api/ops/voice/speak", json={"text": " "}).status_code == 400
    ops_settings.save({"voice": {"enabled": False}})
    assert client.post("/api/ops/voice/speak", json={"text": "hi"}).status_code == 403
    assert client.get("/api/ops/voice").json()["ready"] is False


# ── Voice safety ──────────────────────────────────────────────────────────────

def test_unclear_voice_blocks_every_changing_tool(monkeypatch):
    ran = []
    monkeypatch.setattr(tools.REGISTRY["refresh_analytics"], "handler", lambda **kw: ran.append("refresh") or {"ok": True})
    monkeypatch.setattr(tools.REGISTRY["system_overview"], "handler", lambda: ran.append("overview") or {"ok": True})
    script = [
        _resp([{"type": "tool_use", "id": "t1", "name": "refresh_analytics", "input": {}},
               {"type": "tool_use", "id": "t2", "name": "system_overview", "input": {}}], "tool_use"),
        _resp([{"type": "text", "text": "Did you mean refresh the analytics?"}]),
    ]
    seen = []

    def fake_create(messages, cfg):
        seen.append(list(messages))
        return script.pop(0)
    monkeypatch.setattr(manager, "_create", fake_create)
    out = asyncio.run(manager.chat("pytest refrash anlytics", voice={"confidence": 0.3, "uncertain": True,
                                                                     "reason": "only 30% sure"}))
    assert ran == ["overview"]
    assert any(a["tool"] == "refresh_analytics" and a["status"] == "refused" for a in out["actions"])
    note = seen[0][-1]["content"][0]["text"]
    assert "UNCLEAR" in note and "spoken" in note
    assert any(a["tool"] == "refresh_analytics" and a["outcome"] == "denied" for a in store.list_audit(10))


def test_spoken_request_cannot_skip_approval_even_on_autopilot(monkeypatch):
    ran = []

    async def fake_stop(**kw):
        ran.append(kw)
        return {"ok": True}
    monkeypatch.setattr(tools.REGISTRY["stop_pipeline"], "handler", fake_stop)
    ops_settings.save({"autonomy": "autopilot", "autopilot_allow": ["stop_pipeline"]})
    out = asyncio.run(actions.invoke("stop_pipeline", {"pipeline": "meditation"}, force_queue=True))
    assert out["status"] == "queued" and ran == []
    store.set_action_status(out["action_id"], "denied")
    script = [_resp([{"type": "tool_use", "id": "t1", "name": "stop_pipeline", "input": {"pipeline": "main"}}], "tool_use"),
              _resp([{"type": "text", "text": "Queued."}])]
    monkeypatch.setattr(manager, "_create", lambda messages, cfg: script.pop(0))
    res = asyncio.run(manager.chat("pytest stop main", voice={"confidence": 0.95, "uncertain": False}))
    assert ran == [] and res["actions"][0]["status"] == "queued"
    store.set_action_status(res["actions"][0]["action_id"], "denied")


def test_server_rechecks_the_confidence_floor():
    from web import ops as web_ops
    args = web_ops._chat_args({"message": "start everything", "voice": {"confidence": 0.2, "uncertain": False}})
    assert args["voice"]["uncertain"] is True
    args = web_ops._chat_args({"message": "hi", "voice": {"confidence": "nonsense"}})
    assert args["voice"]["uncertain"] is True
    assert web_ops._chat_args({"message": "hi"})["voice"] is None


# ── Images ────────────────────────────────────────────────────────────────────

def test_image_validation_and_resize():
    from web import ops as web_ops
    out = web_ops._prepare_image({"media_type": "image/png", "data": "data:image/png;base64," + _png(3000, 1000)})
    from PIL import Image
    img = Image.open(io.BytesIO(base64.b64decode(out["data"])))
    assert out["media_type"] == "image/jpeg" and max(img.size) == 1568
    for bad in ({"media_type": "image/svg+xml", "data": _png()}, {"media_type": "image/png", "data": "!!!"},
                {"media_type": "image/png", "data": base64.b64encode(b"not an image").decode()}):
        with pytest.raises(ValueError):
            web_ops._prepare_image(bad)
    with pytest.raises(ValueError, match="at most"):
        web_ops._chat_args({"message": "x", "images": [{"media_type": "image/png", "data": _png()}] * 5})


def test_images_reach_claude_and_the_transcript(monkeypatch):
    seen = []

    def fake_create(messages, cfg):
        seen.append(list(messages))
        return _resp([{"type": "text", "text": "The text is too small."}])
    monkeypatch.setattr(manager, "_create", fake_create)
    img = {"media_type": "image/jpeg", "data": _png()}
    out = asyncio.run(manager.chat("", images=[img]))
    content = seen[0][-1]["content"]
    assert [b["type"] for b in content] == ["text", "image", "text"]
    assert content[2]["text"].startswith("Please review")
    rows = manager.transcript(out["conversation_id"])
    assert rows[0]["images"][0].startswith("data:image/jpeg;base64,")


# ── Streaming, stop and recovery ──────────────────────────────────────────────

def test_stream_route_sends_progress_then_result(client, monkeypatch):
    async def fake_chat(message, cid=None, source="", on_event=None, images=None, voice=None, channel=None):
        await on_event({"type": "tool_start", "tool": "list_channels", "id": "t1"})
        await on_event({"type": "tool_end", "tool": "list_channels", "id": "t1", "status": "ok"})
        return {"conversation_id": "c9", "reply": "fine", "actions": [], "tool_calls": 1, "visuals": [],
                "channel_seen": channel}
    monkeypatch.setattr(manager, "chat", fake_chat)
    r = client.post("/api/ops/chat/stream", json={"message": "pytest hi", "channel": "SereneScape"})
    lines = [json.loads(x) for x in r.text.splitlines() if x.strip()]
    types = [x["type"] for x in lines]
    assert r.status_code == 200 and types[0] == "accepted" and types[-1] == "result"
    assert "tool_start" in types and lines[-1]["channel_seen"] == "SereneScape"

    async def broken(*a, **k):
        raise manager.ManagerUnavailable("no credit")
    monkeypatch.setattr(manager, "chat", broken)
    last = [json.loads(x) for x in client.post("/api/ops/chat/stream", json={"message": "x"}).text.splitlines()][-1]
    assert last == {"type": "error", "error": "no credit", "status": 503}
    assert client.post("/api/ops/chat/stream", json={"message": ""}).status_code == 400
    assert client.post("/api/ops/chat/cancel", json={"request_id": "nope"}).status_code == 404


def test_stopped_turn_is_repaired_on_the_next_message(monkeypatch):
    cid = store.create_conversation("pytest stopped", "dashboard")
    store.append_message(cid, "user", [{"type": "text", "text": "check things"}])
    store.append_message(cid, "assistant", [{"type": "tool_use", "id": "tu_1", "name": "system_overview", "input": {}}])
    seen = []

    def fake_create(messages, cfg):
        seen.append(list(messages))
        return _resp([{"type": "text", "text": "ok"}])
    monkeypatch.setattr(manager, "_create", fake_create)
    asyncio.run(manager.chat("pytest and now?", cid))
    last = seen[0][-1]
    assert last["role"] == "user" and last["content"][0]["type"] == "tool_result"
    assert last["content"][0]["tool_use_id"] == "tu_1"
    roles = [m["role"] for m in seen[0]]
    assert all(a != b for a, b in zip(roles, roles[1:]))      # strictly alternating


def test_consecutive_user_turns_are_merged():
    msgs = manager._api_messages([{"role": "user", "content": "a"},
                                  {"role": "user", "content": [{"type": "text", "text": "b"}]},
                                  {"role": "assistant", "content": [{"type": "text", "text": "c"}]}])
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert [b["text"] for b in msgs[0]["content"]] == ["a", "b"]


def test_visual_cards_come_from_tool_results_and_replay(monkeypatch):
    data = {"channels": [{"title": "Pytest Ch", "live": {"subscribers": 3}}]}
    monkeypatch.setattr(tools.REGISTRY["list_channels"], "handler", lambda refresh=False: data)
    script = [_resp([{"type": "tool_use", "id": "t1", "name": "list_channels", "input": {}}], "tool_use"),
              _resp([{"type": "text", "text": "You have one channel."}])]
    monkeypatch.setattr(manager, "_create", lambda messages, cfg: script.pop(0))
    events = []

    async def on_event(ev):
        events.append(ev)
    out = asyncio.run(manager.chat("pytest channels", on_event=on_event))
    assert out["visuals"][0]["tool"] == "list_channels" and out["visuals"][0]["data"] == data
    end = next(e for e in events if e["type"] == "tool_end")
    assert end["visual"]["data"] == data and end["id"] == "t1"
    rows = manager.transcript(out["conversation_id"])
    tool_row = next(r for r in rows if r["role"] == "tool")
    assert tool_row["status"] == "ok" and tool_row["visual"]["data"] == data
    assert manager._visual("save_note", {}, {"ok": True}) is None
    big = {"videos": [{"title": "x" * 50, "seo": "y" * 5000} for _ in range(60)]}
    slim = manager._visual("list_videos", {}, big)
    assert len(slim["data"]["videos"]) == 25 and "seo" not in slim["data"]["videos"][0]


# ── Home screen data ──────────────────────────────────────────────────────────

def test_home_route_isolates_failures(client, monkeypatch):
    import channels
    monkeypatch.setattr(channels, "overview", lambda refresh=False: (_ for _ in ()).throw(RuntimeError("quota")))
    d = client.get("/api/ops/home").json()
    assert d["channels"] is None and "quota" in d["errors"]["channels"]
    for key in ("pending", "health", "manager", "videos", "running", "activity", "conversations"):
        assert key in d and key not in d["errors"], key
    assert d["manager"]["autonomy"] == "approve"


def test_health_score_and_history():
    assert watchdog.health_score({"critical": 1, "warning": 2, "info": 1}) == 100 - 20 - 14 - 1
    assert watchdog.health_score({"critical": 9}) == 0
    import state_store
    state_store.save("ops_health_history", [])
    watchdog._record_history({"checked_at": "2026-12-06T00:00:00+00:00", "summary": {"score": 93, "status": "warning"}})
    assert watchdog.history()[-1]["score"] == 93


# ── Page ──────────────────────────────────────────────────────────────────────

def test_page_has_accessible_voice_controls_and_no_secrets():
    html = (Path(__file__).resolve().parent.parent / "templates" / "index.html").read_text(encoding="utf-8")
    for needle in ('role="log"', 'aria-live="polite"', "aria-label=\"Send message\"",
                   "aria-label=\"Attach images or thumbnails\"", "'Speak to the assistant'",
                   "/api/ops/chat/stream", "/api/ops/voice/transcribe", "/api/ops/voice/speak",
                   "prefers-reduced-motion", "opsEscape()"):
        assert needle in html, needle
    assert "api.openai.com" not in html and "elevenlabs.io" not in html and "xi-api-key" not in html
