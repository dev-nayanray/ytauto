"""
Telegram side of the AI Operations Manager.

  any plain message      → a chat with the manager (one running conversation per chat)
  /m <text>, /manager    → same
  /newchat               → start a fresh conversation
  /brief                 → today's brief (writes one if none yet today)
  /report [channel]      → weekly report, or a channel report
  /health                → run the health checks now
  /approvals             → actions waiting for approval, with buttons
  Approve / Deny buttons → callback queries "ops:approve:<id>" / "ops:deny:<id>"
"""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import date
from typing import Any, Callable

logger = logging.getLogger(__name__)

COMMANDS = {"m", "manager", "newchat", "brief", "report", "health", "approvals"}
MENU = [
    {"command": "m", "description": "Talk to the AI Manager  /m how are my channels?"},
    {"command": "brief", "description": "Today's AI Manager brief"},
    {"command": "report", "description": "Weekly report  /report meditation"},
    {"command": "health", "description": "Run the system health check"},
    {"command": "approvals", "description": "Actions waiting for your approval"},
    {"command": "newchat", "description": "Start a new AI Manager conversation"},
]
_CONV_KEY = "ops_telegram_conversation"

Reply = Callable[..., Any]


def _conv(chat_id: Any) -> str | None:
    import state_store
    return (state_store.load(_CONV_KEY, default={}) or {}).get(str(chat_id))


def _set_conv(chat_id: Any, cid: str | None) -> None:
    import state_store

    def upd(cur):
        cur = dict(cur or {})
        if cid:
            cur[str(chat_id)] = cid
        else:
            cur.pop(str(chat_id), None)
        return cur
    state_store.update(_CONV_KEY, upd, default={})


def is_ops(text: str) -> bool:
    """True for plain (non-command) messages and the manager's own commands."""
    text = (text or "").strip()
    if not text:
        return False
    if not text.startswith("/"):
        return True
    return text.split()[0].lower().lstrip("/").split("@")[0] in COMMANDS


def _buttons(action_id: str) -> dict:
    return {"inline_keyboard": [[{"text": "✅ Approve", "callback_data": f"ops:approve:{action_id}"},
                                 {"text": "✖ Deny", "callback_data": f"ops:deny:{action_id}"}]]}


async def handle(text: str, chat_id: Any, reply: Reply, post: Reply) -> bool:
    """Handle an ops command or a plain message. Returns False if it is not ours."""
    from ops import actions, manager, reports, store, watchdog
    text = (text or "").strip()
    if text.startswith("/"):
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower().lstrip("/").split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd not in COMMANDS:
            return False
    else:
        cmd, arg = "m", text

    if cmd == "newchat":
        _set_conv(chat_id, None)
        reply(chat_id, "🧭 New conversation started. What do you need?")
        return True

    if cmd in ("m", "manager"):
        if not arg:
            reply(chat_id, "Usage: <code>/m your question</code> — or just send a normal message.")
            return True
        await asyncio.to_thread(post, "sendChatAction", json={"chat_id": chat_id, "action": "typing"})
        try:
            out = await manager.chat(arg, _conv(chat_id), source="telegram")
        except manager.ManagerUnavailable as exc:
            reply(chat_id, f"⚠️ {html.escape(str(exc))}")
            return True
        except Exception as exc:
            logger.warning(f"telegram manager chat failed: {exc}")
            reply(chat_id, f"⚠️ Something went wrong: {html.escape(str(exc)[:200])}")
            return True
        _set_conv(chat_id, out["conversation_id"])
        for chunk in _chunks(reports.markdown_to_telegram(out["reply"], limit=12000)):
            reply(chat_id, chunk)
        for a in out["actions"]:
            if a.get("status") == "queued" and a.get("action_id") and not a.get("already_pending"):
                await asyncio.to_thread(post, "sendMessage", json={
                    "chat_id": chat_id, "parse_mode": "HTML", "reply_markup": _buttons(a["action_id"]),
                    "text": f"⏳ <b>Approval needed</b>\n{html.escape(a.get('summary') or a['tool'])}"})
        return True

    if cmd == "brief":
        rep = store.latest_report("daily")
        if not rep or not rep["created_at"].startswith(date.today().isoformat()):
            reply(chat_id, "🧭 Writing today's brief…")
            rep = await asyncio.to_thread(reports.generate, "daily")
        _send_report(rep, chat_id, reply)
        return True

    if cmd == "report":
        reply(chat_id, "🧭 Writing the report — this takes about a minute…")
        rep = await asyncio.to_thread(reports.generate, "channel" if arg else "weekly", arg or None)
        _send_report(rep, chat_id, reply)
        return True

    if cmd == "health":
        res = await watchdog.run(actor="telegram", notify=False)
        s = res["summary"]
        icon = {"ok": "🟢", "warning": "🟠", "critical": "🔴"}[s["status"]]
        lines = [f"{icon} <b>System health: {s['status']}</b>"]
        for f in res["findings"][:10]:
            dot = {"critical": "🔴", "warning": "🟠", "info": "🔵"}.get(f["severity"], "•")
            lines.append(f"{dot} {html.escape(f['title'])}")
        if res["auto_fixed"]:
            lines.append("🛠 Fixed: " + html.escape("; ".join(res["auto_fixed"])))
        reply(chat_id, "\n".join(lines))
        return True

    if cmd == "approvals":
        pending = store.list_actions("pending", 10)
        if not pending:
            reply(chat_id, "✅ Nothing is waiting for your approval.")
            return True
        for a in pending:
            await asyncio.to_thread(post, "sendMessage", json={
                "chat_id": chat_id, "parse_mode": "HTML", "reply_markup": _buttons(a["id"]),
                "text": f"⏳ {html.escape(actions.describe(a))}"
                        + (f"\n<i>{html.escape(a['reason'])}</i>" if a.get("reason") else "")})
        return True
    return False


async def handle_callback(cq: dict, authorized_chat: str, post: Reply) -> None:
    """Approve / Deny button presses."""
    from ops import actions
    data = cq.get("data") or ""
    chat_id = ((cq.get("message") or {}).get("chat") or {}).get("id")
    cq_id = cq.get("id")
    if str(chat_id) != str(authorized_chat).strip() or not data.startswith("ops:"):
        await asyncio.to_thread(post, "answerCallbackQuery", json={"callback_query_id": cq_id})
        return
    _, verb, aid = (data.split(":", 2) + ["", ""])[:3]
    if verb == "approve":
        out = await actions.approve(aid, decided_by="owner (telegram)")
        ok = out.get("status") == "ok"
        text = (f"✅ Done: {out.get('summary')}" if ok else
                f"⚠️ {out.get('summary') or 'Action'} — {out.get('error') or 'failed'}")
    elif verb == "deny":
        out = actions.deny(aid, decided_by="owner (telegram)")
        text = "✖ Denied." if out.get("status") == "denied" else f"⚠️ {out.get('error')}"
    else:
        text = "Unknown button."
    await asyncio.to_thread(post, "answerCallbackQuery", json={"callback_query_id": cq_id, "text": text[:190]})
    msg = cq.get("message") or {}
    if msg.get("message_id"):
        await asyncio.to_thread(post, "editMessageText", json={
            "chat_id": chat_id, "message_id": msg["message_id"], "parse_mode": "HTML",
            "text": html.escape((msg.get("text") or "")[:3000]) + "\n\n" + html.escape(text)})


def _send_report(rep: dict, chat_id: Any, reply: Reply) -> None:
    from ops import reports
    body = f"🧭 <b>{html.escape(rep['title'])}</b>\n\n" + reports.markdown_to_telegram(rep["body"], limit=12000)
    for chunk in _chunks(body):
        reply(chat_id, chunk)


def _chunks(text: str, size: int = 3900) -> list[str]:
    """Split on line breaks into Telegram-sized messages without cutting an HTML tag pair."""
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > size and cur:
            out.append(cur)
            cur = ""
        cur += (("\n" if cur else "") + line)[: size]
    if cur:
        out.append(cur)
    return out or [""]
