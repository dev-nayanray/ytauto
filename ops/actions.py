"""
Policy: decide whether a tool call runs now, waits for approval, or is refused,
and record every outcome in the audit log.

            read    safe                 approval
observe     run     refuse               refuse
suggest     run     queue for approval   queue for approval
approve     run     run                  queue for approval
autopilot   run     run                  run if allow-listed, else queue
"""
from __future__ import annotations

import logging
from typing import Optional

from ops import settings as ops_settings
from ops import store, tools

logger = logging.getLogger(__name__)


def decide(tool: tools.Tool, cfg: Optional[dict] = None) -> str:
    """Return 'run', 'queue' or 'refuse' for this tool under the current autonomy level."""
    cfg = cfg or ops_settings.load()
    level = cfg.get("autonomy", "approve")
    if tool.tier == "read":
        return "run"
    if level == "observe":
        return "refuse"
    if level == "suggest":
        return "queue"
    if tool.tier == "safe":
        return "run"
    if level == "autopilot" and tool.name in (cfg.get("autopilot_allow") or []):
        return "run"
    return "queue"


async def invoke(name: str, params: dict, actor: str = "manager", conversation_id: str = "",
                 reason: str = "", force_queue: bool = False) -> dict:
    """
    Entry point for the manager, the watchdog and the scheduler.
    Returns {"status": "ok"|"error"|"queued"|"refused", ...}.
    force_queue: an approval-tier tool always waits for the owner, even on autopilot
    (used for spoken requests, so voice can never skip the approval step).
    """
    tool = tools.get(name)
    if tool is None:
        return {"status": "error", "error": f"unknown tool {name!r}"}
    params = dict(params or {})
    reason = reason or str(params.get("reason") or "")
    verdict = decide(tool)
    if force_queue and tool.tier == "approval" and verdict == "run":
        verdict = "queue"
    if verdict == "refuse":
        store.audit(actor, name, tool.tier, params, "denied", "autonomy level is observe", conversation_id)
        return {"status": "refused",
                "message": "The autonomy level is 'observe' — I can only look and report, not act. "
                           "Ask the owner to raise it in AI Manager settings."}
    if verdict == "queue":
        existing = store.find_open_action(name, params)
        if existing:
            return {"status": "queued", "action_id": existing["id"], "already_pending": True,
                    "summary": tool.describe_action(params),
                    "message": "An identical request is already waiting for approval."}
        action = store.create_pending(name, params, reason, requested_by=conversation_id or actor)
        store.audit(actor, name, tool.tier, params, "queued", f"action {action['id']}", conversation_id)
        await _notify_pending(action, tool)
        return {"status": "queued", "action_id": action["id"], "summary": tool.describe_action(params),
                "message": "Waiting for the owner's approval (dashboard AI Manager page or Telegram)."}
    return await _execute(tool, params, actor, conversation_id)


async def _execute(tool: tools.Tool, params: dict, actor: str, conversation_id: str = "") -> dict:
    try:
        result = await tools.call(tool.name, params)
    except Exception as exc:
        logger.warning(f"ops tool {tool.name} failed: {exc}")
        store.audit(actor, tool.name, tool.tier, params, "error", f"{type(exc).__name__}: {exc}", conversation_id)
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    failed = isinstance(result, dict) and (result.get("ok") is False or ("error" in result and len(result) <= 3))
    if tool.tier != "read" or failed:
        store.audit(actor, tool.name, tool.tier, params, "error" if failed else "ok",
                    tools.compact(result, 1500), conversation_id)
    return {"status": "error" if failed else "ok", "result": result}


async def approve(action_id: str, decided_by: str = "owner") -> dict:
    """The owner approved a pending action: run it now and store the outcome."""
    action = store.get_pending(action_id)
    if not action:
        return {"status": "error", "error": "no such action"}
    if not store.claim_action(action_id, decided_by):
        return {"status": "error", "error": f"action is already {action['status']}"}
    tool = tools.get(action["tool"])
    if tool is None:
        store.set_action_status(action_id, "failed", {"error": "tool no longer exists"})
        return {"status": "error", "error": "tool no longer exists"}
    out = await _execute(tool, action["params"], "human", action.get("requested_by") or "")
    store.set_action_status(action_id, "executed" if out["status"] == "ok" else "failed",
                            out.get("result") if out["status"] == "ok" else {"error": out.get("error") or out.get("result")})
    return {"status": out["status"], "action_id": action_id, "summary": tool.describe_action(action["params"]),
            "result": out.get("result"), "error": out.get("error")}


def deny(action_id: str, decided_by: str = "owner", note: str = "") -> dict:
    action = store.get_pending(action_id)
    if not action:
        return {"status": "error", "error": "no such action"}
    if action["status"] != "pending":
        return {"status": "error", "error": f"action is already {action['status']}"}
    store.set_action_status(action_id, "denied", {"note": note} if note else None, decided_by)
    store.audit("human", action["tool"], "approval", action["params"], "denied", note, action.get("requested_by") or "")
    return {"status": "denied", "action_id": action_id}


def describe(action: dict) -> str:
    tool = tools.get(action["tool"])
    return tool.describe_action(action["params"]) if tool else action["tool"]


async def _notify_pending(action: dict, tool: tools.Tool) -> None:
    """Tell the owner on Telegram, with Approve / Deny buttons."""
    cfg = ops_settings.load()
    if not cfg.get("notify_telegram", True):
        return
    try:
        import asyncio
        import telegram_bot as tg
        text = (f"🧭 <b>Approval needed</b>\n{tg.esc(tool.describe_action(action['params']))}"
                + (f"\n<i>{tg.esc(action.get('reason') or '')}</i>" if action.get("reason") else "")
                + f"\nID: <code>{action['id']}</code>")
        markup = {"inline_keyboard": [[
            {"text": "✅ Approve", "callback_data": f"ops:approve:{action['id']}"},
            {"text": "✖ Deny", "callback_data": f"ops:deny:{action['id']}"},
        ]]}
        await asyncio.to_thread(tg._api, "sendMessage", json={
            "chat_id": tg.TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML", "reply_markup": markup})
    except Exception as exc:
        logger.debug(f"pending-action telegram notify failed: {exc}")
