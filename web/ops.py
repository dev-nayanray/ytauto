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


@router.post("/api/ops/chat")
async def ops_chat(request: Request) -> JSONResponse:
    from ops import manager
    body = await _body(request)
    message = str(body.get("message") or "").strip()
    if not message:
        return JSONResponse({"error": "message is empty"}, status_code=400)
    if len(message) > 8000:
        return JSONResponse({"error": "message is too long (8,000 characters max)"}, status_code=400)

    async def on_event(ev: dict) -> None:
        await _core._broadcast({**ev, "event": ev.get("type"), "type": "ops_event"})
    try:
        out = await manager.chat(message, body.get("conversation_id") or None, source="dashboard",
                                 on_event=on_event)
    except manager.ManagerUnavailable as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if any(a.get("status") == "queued" for a in out["actions"]):
        await _core._broadcast({"type": "ops_pending"})
    return JSONResponse(out)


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
