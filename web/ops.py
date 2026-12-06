"""AI Operations Manager API: chat, approvals, reports, health, audit, settings, scorecards.

All routes sit behind the dashboard's auth middleware like every other /api route.
Live progress of a chat (tool calls) is pushed over the websocket as
{"type": "ops_event", ...}.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from web import core as _core

router = APIRouter()


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@router.get("/api/ops/status")
async def ops_status() -> JSONResponse:
    from ops import manager, store, watchdog
    from ops import settings as ops_settings
    cfg = ops_settings.load()
    ok, why = await asyncio.to_thread(manager.preflight, cfg)
    return JSONResponse({
        "settings": cfg,
        "ready": ok, "not_ready_reason": why,
        "month_spend_usd": round(await asyncio.to_thread(manager.month_spend), 4),
        "pending": len(store.list_actions("pending", 200)),
        "health": watchdog.last_result(),
        "reports": store.list_reports(None, 8),
        "conversations": store.list_conversations(15),
    })


MAX_IMAGES = 4
MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_RUNNING: dict[str, asyncio.Task] = {}


def _prepare_image(item: dict) -> dict:
    """Validate one uploaded image and shrink it to what Claude actually looks at (long side 1568 px)."""
    import base64
    import io

    from PIL import Image
    mt = str(item.get("media_type") or "").lower()
    if mt not in IMAGE_TYPES:
        raise ValueError("images must be PNG, JPEG, WebP or GIF")
    data = str(item.get("data") or "")
    if "," in data and data.startswith("data:"):
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        raise ValueError("an image could not be read (bad base64)") from None
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("each image must be under 8 MB")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:
        raise ValueError("an attachment is not a valid image") from None
    img.thumbnail((1568, 1568))
    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=88)
    return {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}


def _chat_args(body: dict) -> dict:
    """Validated arguments for manager.chat from a request body (raises ValueError)."""
    message = str(body.get("message") or "").strip()
    raw_images = body.get("images") or []
    if not isinstance(raw_images, list):
        raise ValueError("images must be a list")
    if len(raw_images) > MAX_IMAGES:
        raise ValueError(f"attach at most {MAX_IMAGES} images")
    images = [_prepare_image(i) for i in raw_images if isinstance(i, dict)]
    if not message and not images:
        raise ValueError("message is empty")
    if len(message) > 8000:
        raise ValueError("message is too long (8,000 characters max)")
    voice = body.get("voice")
    if isinstance(voice, dict):
        try:
            conf = max(0.0, min(1.0, float(voice.get("confidence"))))
        except (TypeError, ValueError):
            conf = None
        # The server re-checks the threshold so a client cannot mark a shaky transcript as clear.
        from ops import settings as ops_settings
        floor = float((ops_settings.load().get("voice") or {}).get("min_confidence", 0.55))
        voice = {"confidence": conf, "reason": str(voice.get("reason") or "")[:200],
                 "uncertain": bool(voice.get("uncertain")) or conf is None or conf < floor}
    else:
        voice = None
    channel = str(body.get("channel") or "").strip()[:80] or None
    return {"message": message, "conversation_id": body.get("conversation_id") or None,
            "images": images, "voice": voice, "channel": channel}


@router.post("/api/ops/chat")
async def ops_chat(request: Request) -> JSONResponse:
    from ops import manager
    body = await _body(request)
    try:
        args = await asyncio.to_thread(_chat_args, body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    async def on_event(ev: dict) -> None:
        await _core._broadcast({**ev, "event": ev.get("type"), "type": "ops_event"})
    try:
        out = await manager.chat(args["message"], args["conversation_id"], source="dashboard",
                                 on_event=on_event, images=args["images"], voice=args["voice"],
                                 channel=args["channel"])
    except manager.ManagerUnavailable as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if any(a.get("status") == "queued" for a in out["actions"]):
        await _core._broadcast({"type": "ops_pending"})
    return JSONResponse(out)


@router.post("/api/ops/chat/stream")
async def ops_chat_stream(request: Request):
    """
    The same chat, streamed as newline-delimited JSON so the page can show each tool as it runs:
      {"type": "thinking"|"tool_start"|"tool_end"|"done", ...}   progress
      {"type": "result", ...chat output...}                       final answer
      {"type": "error", "error": str, "status": int}              failure
      {"type": "cancelled"}                                       the owner pressed Stop
    """
    import json as _json
    import uuid

    from fastapi.responses import StreamingResponse

    from ops import manager
    body = await _body(request)
    try:
        args = await asyncio.to_thread(_chat_args, body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    rid = str(body.get("request_id") or uuid.uuid4().hex)[:64]
    queue: asyncio.Queue = asyncio.Queue()

    async def on_event(ev: dict) -> None:
        await queue.put(ev)
        await _core._broadcast({**ev, "event": ev.get("type"), "type": "ops_event"})

    async def run() -> None:
        try:
            out = await manager.chat(args["message"], args["conversation_id"], source="dashboard",
                                     on_event=on_event, images=args["images"], voice=args["voice"],
                                     channel=args["channel"])
            if any(a.get("status") == "queued" for a in out["actions"]):
                await _core._broadcast({"type": "ops_pending"})
            await queue.put({"type": "result", **out})
        except asyncio.CancelledError:
            await queue.put({"type": "cancelled"})
            raise
        except manager.ManagerUnavailable as exc:
            await queue.put({"type": "error", "error": str(exc), "status": 503})
        except ValueError as exc:
            await queue.put({"type": "error", "error": str(exc), "status": 400})
        except Exception as exc:
            _core.logger.warning(f"ops chat failed: {exc}")
            await queue.put({"type": "error", "error": f"{type(exc).__name__}: {str(exc)[:300]}", "status": 500})

    task = asyncio.create_task(run())
    _RUNNING[rid] = task

    async def stream():
        try:
            yield _json.dumps({"type": "accepted", "request_id": rid}) + "\n"
            while True:
                ev = await queue.get()
                yield _json.dumps(ev, ensure_ascii=False, default=str) + "\n"
                if ev.get("type") in ("result", "error", "cancelled"):
                    break
        finally:
            _RUNNING.pop(rid, None)
            if not task.done():          # the page went away or the owner pressed Stop
                task.cancel()

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post("/api/ops/chat/cancel")
async def ops_chat_cancel(request: Request) -> JSONResponse:
    body = await _body(request)
    task = _RUNNING.get(str(body.get("request_id") or ""))
    if task is None or task.done():
        return JSONResponse({"ok": False, "error": "nothing is running with that id"}, status_code=404)
    task.cancel()
    return JSONResponse({"ok": True})


@router.get("/api/ops/home")
async def ops_home() -> JSONResponse:
    """Everything the AI Manager home screen shows, from live data only (each part fails on its own)."""
    from ops import actions, inventory, manager, store, tools, watchdog
    from ops import settings as ops_settings
    out: dict = {"errors": {}}

    async def part(name: str, fn):
        try:
            out[name] = await asyncio.to_thread(fn)
        except Exception as exc:
            out[name] = None
            out["errors"][name] = f"{type(exc).__name__}: {str(exc)[:200]}"

    def _channels():
        import channels
        data = channels.overview(refresh=False)
        rows = []
        for ch in data.get("channels", []):
            live = ch.get("live") or {}
            rows.append({"id": ch.get("id"), "title": live.get("title") or ch.get("title") or ch.get("label"),
                         "handle": live.get("handle"), "thumbnail": live.get("thumbnail"),
                         "subscribers": live.get("subscribers"), "views": live.get("views"),
                         "videos": live.get("videos"), "roles": ch.get("roles") or [],
                         "connected": bool(ch.get("connected")), "error": ch.get("error"),
                         "pipelines": ch.get("pipelines") or {}})
        return rows

    def _engines():
        import engine_registry as er
        d = er.get_all_engine_health()
        return {"summary": d.get("summary") or {}, "account_exhausted": d.get("account_exhausted")}

    def _pending():
        rows = store.list_actions("pending", 20)
        for a in rows:
            a["summary"] = actions.describe(a)
        return rows

    def _health():
        last = watchdog.last_result()
        if last and "score" not in (last.get("summary") or {}):
            last["summary"]["score"] = watchdog.health_score(last["summary"])
        return {"last": last, "history": watchdog.history(48)}

    def _manager():
        cfg = ops_settings.load()
        ok, why = manager.preflight(cfg)
        return {"ready": ok, "not_ready_reason": why, "persona_name": cfg.get("persona_name"),
                "owner_name": cfg.get("owner_name") or "",
                "autonomy": cfg.get("autonomy"), "month_spend_usd": round(manager.month_spend(), 4),
                "monthly_budget_usd": cfg.get("monthly_budget_usd")}

    await asyncio.gather(
        part("channels", _channels), part("engines", _engines), part("pending", _pending),
        part("health", _health), part("manager", _manager),
        part("videos", inventory.counts), part("running", tools.running_pipelines),
        part("activity", lambda: store.list_audit(12)),
        part("conversations", lambda: store.list_conversations(30)),
    )
    return JSONResponse(out)


# ── Voice ─────────────────────────────────────────────────────────────────────

@router.get("/api/ops/voice")
async def ops_voice_status() -> JSONResponse:
    from ops import voice
    return JSONResponse(await asyncio.to_thread(voice.status))


@router.post("/api/ops/voice/warmup")
async def ops_voice_warmup() -> JSONResponse:
    from ops import voice
    try:
        return JSONResponse(await asyncio.to_thread(voice.warmup))
    except voice.VoiceError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Could not load the speech model: {exc}"}, status_code=500)


@router.post("/api/ops/voice/transcribe")
async def ops_voice_transcribe(request: Request) -> JSONResponse:
    """Raw audio in the request body (Content-Type audio/webm, audio/ogg, audio/wav …) → transcript."""
    from ops import settings as ops_settings
    from ops import voice
    if not (ops_settings.load().get("voice") or {}).get("enabled", True):
        return JSONResponse({"error": "Voice is turned off in AI Manager settings."}, status_code=403)
    mime = request.headers.get("content-type", "audio/webm")
    if not mime.startswith("audio/"):
        return JSONResponse({"error": "send the recording as audio/* in the request body"}, status_code=415)
    audio = await request.body()
    interim = request.query_params.get("interim") in ("1", "true")
    try:
        return JSONResponse(await asyncio.to_thread(voice.transcribe, audio, mime, interim))
    except voice.VoiceError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503 if "provider" in str(exc) else 400)


@router.post("/api/ops/voice/speak")
async def ops_voice_speak(request: Request):
    from fastapi.responses import Response

    from ops import settings as ops_settings
    from ops import voice
    if not (ops_settings.load().get("voice") or {}).get("enabled", True):
        return JSONResponse({"error": "Voice is turned off in AI Manager settings."}, status_code=403)
    body = await _body(request)
    text = str(body.get("text") or "")
    if not text.strip():
        return JSONResponse({"error": "text is empty"}, status_code=400)
    try:
        audio, mime, provider = await asyncio.to_thread(voice.synthesize, text)
    except voice.VoiceError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    return Response(audio, media_type=mime, headers={"Cache-Control": "no-store", "X-Voice-Provider": provider})


@router.get("/api/ops/conversations")
async def ops_conversations() -> JSONResponse:
    from ops import store
    return JSONResponse({"conversations": store.list_conversations(50)})


@router.get("/api/ops/conversations/{cid}")
async def ops_conversation(cid: str) -> JSONResponse:
    from ops import manager, store
    conv = store.get_conversation(cid)
    if not conv:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"conversation": conv, "messages": manager.transcript(cid)})


@router.delete("/api/ops/conversations/{cid}")
async def ops_conversation_delete(cid: str) -> JSONResponse:
    from ops import store
    store.delete_conversation(cid)
    return JSONResponse({"ok": True})


@router.get("/api/ops/actions")
async def ops_actions(status: str = "pending") -> JSONResponse:
    from ops import actions, store
    rows = store.list_actions(None if status == "all" else status, 100)
    for a in rows:
        a["summary"] = actions.describe(a)
    return JSONResponse({"actions": rows})


@router.post("/api/ops/actions/{aid}/approve")
async def ops_action_approve(aid: str) -> JSONResponse:
    from ops import actions
    out = await actions.approve(aid, decided_by="owner (dashboard)")
    await _core._broadcast({"type": "ops_pending"})
    return JSONResponse(out, status_code=200 if out.get("status") == "ok" else 400)


@router.post("/api/ops/actions/{aid}/deny")
async def ops_action_deny(aid: str, request: Request) -> JSONResponse:
    from ops import actions
    body = await _body(request)
    out = actions.deny(aid, decided_by="owner (dashboard)", note=str(body.get("note") or "")[:300])
    await _core._broadcast({"type": "ops_pending"})
    return JSONResponse(out, status_code=200 if out.get("status") == "denied" else 400)


@router.get("/api/ops/reports")
async def ops_reports(kind: str = "all") -> JSONResponse:
    from ops import store
    return JSONResponse({"reports": store.list_reports(None if kind == "all" else kind, 50)})


@router.get("/api/ops/reports/{rid}")
async def ops_report(rid: str) -> JSONResponse:
    from ops import store
    rep = store.get_report(rid)
    if not rep:
        return JSONResponse({"error": "not found"}, status_code=404)
    rep.pop("data", None)
    return JSONResponse(rep)


@router.post("/api/ops/reports/generate")
async def ops_report_generate(request: Request) -> JSONResponse:
    from ops import reports
    body = await _body(request)
    kind = body.get("kind") or "daily"
    if kind not in reports.REPORT_KINDS:
        return JSONResponse({"error": f"kind must be one of {', '.join(reports.REPORT_KINDS)}"}, status_code=400)
    rep = await asyncio.to_thread(reports.generate, kind, body.get("channel") or None)
    if body.get("send_telegram"):
        await asyncio.to_thread(reports.deliver, rep)
    rep.pop("data", None)
    return JSONResponse(rep)


@router.get("/api/ops/health")
async def ops_health() -> JSONResponse:
    from ops import watchdog
    return JSONResponse(watchdog.last_result() or {"summary": None, "findings": []})


@router.post("/api/ops/health/run")
async def ops_health_run() -> JSONResponse:
    from ops import watchdog
    res = await watchdog.run(actor="human", notify=False)
    return JSONResponse(res)


@router.get("/api/ops/audit")
async def ops_audit(limit: int = 100) -> JSONResponse:
    from ops import store
    return JSONResponse({"audit": store.list_audit(max(1, min(int(limit), 500)))})


@router.get("/api/ops/settings")
async def ops_settings_get() -> JSONResponse:
    from ops import settings as ops_settings
    from ops import tools
    tools.load_all()
    approval_tools = sorted(n for n, t in tools.REGISTRY.items() if t.tier == "approval")
    return JSONResponse({"settings": ops_settings.load(), "autonomy_levels": list(ops_settings.AUTONOMY_LEVELS),
                         "approval_tools": approval_tools})


@router.post("/api/ops/settings")
async def ops_settings_save(request: Request) -> JSONResponse:
    from ops import settings as ops_settings
    body = await _body(request)
    allowed = set(ops_settings.DEFAULTS)
    updates = {k: v for k, v in body.items() if k in allowed}
    try:
        saved = ops_settings.save(updates)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"settings": saved})


@router.get("/api/ops/calendar")
async def ops_calendar(days: int = 7) -> JSONResponse:
    from ops import scheduler
    return JSONResponse(await asyncio.to_thread(scheduler.plan_calendar, max(1, min(int(days), 14))))


@router.get("/api/ops/scorecards")
async def ops_scorecards() -> JSONResponse:
    from ops import auditor, reports
    roles = reports._roles()
    channels_ = {}
    for r in roles:
        try:
            channels_[r] = await asyncio.to_thread(auditor.channel_scorecard, r)
        except Exception as exc:
            channels_[r] = {"error": str(exc)[:200]}
    videos = await asyncio.to_thread(auditor.audit_recent, "all", 20)
    return JSONResponse({"channels": channels_, "videos": videos})


@router.get("/api/ops/video/{slug}/audit")
async def ops_video_audit(slug: str, vision: bool = False) -> JSONResponse:
    from ops import auditor
    card = await asyncio.to_thread(auditor.video_scorecard, slug, vision)
    return JSONResponse(card, status_code=404 if card.get("error") else 200)
