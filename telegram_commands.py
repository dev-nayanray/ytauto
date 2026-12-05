"""
Telegram command bot — full pipeline control via chat commands.

Commands:
  /start          Welcome message
  /help           List all commands
  /status         Pipeline status (running / idle, current keyword)
  /run [N] [dry]  Start pipeline (N videos, optional dry-run)
  /stop           Ask the pipeline to stop after the current video
  /stats          Channel analytics summary
  /videos         List last 5 videos with YouTube links
  /shorts         List all generated YouTube Shorts
  /short <kw>     Generate a Short for a video by keyword or slug
  /schedule       Show current schedule config
"""
import asyncio
import logging
import re
from typing import Callable, Awaitable, Any

import requests

from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

logger = logging.getLogger(__name__)

def _base() -> str:
    # Built per call: the token can change from the dashboard Settings without a restart.
    return f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"


# Chats that messaged the bot but aren't TELEGRAM_CHAT_ID — shown in Settings
# so the owner can pick their own id ({chat_id: {"name", "at"}}).
recent_unknown_chats: dict[str, dict] = {}
listener_state: dict[str, Any] = {"running": False, "bot": None, "error": None}
_told_chat_id: set[str] = set()      # chats already told their id (once per run)
_bg_tasks: set = set()               # keep references so background replies aren't garbage-collected


def _background(coro) -> None:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)

# Commands shown in Telegram's menu
_COMMANDS = [
    {"command": "start",    "description": "Welcome message"},
    {"command": "help",     "description": "All available commands"},
    {"command": "status",   "description": "Pipeline status"},
    {"command": "run",      "description": "Start pipeline  /run 2  or  /run 2 dry"},
    {"command": "stop",     "description": "Stop pipeline after current video"},
    {"command": "stats",    "description": "Channel analytics"},
    {"command": "channels", "description": "All your channels at a glance"},
    {"command": "videos",   "description": "Recent videos list"},
    {"command": "shorts",   "description": "Generated Shorts list"},
    {"command": "short",    "description": "Generate short  /short <keyword>"},
    {"command": "schedule", "description": "Show schedule config"},
    {"command": "review",   "description": "List videos held for review"},
    {"command": "approve",  "description": "Approve a held video  /approve <slug>"},
    {"command": "reject",   "description": "Reject a held video  /reject <slug>"},
    {"command": "ask",      "description": "Ask the growth intelligence layer  /ask <question>"},
]
try:
    from ops.telegram import MENU as _OPS_MENU
    _COMMANDS = _OPS_MENU + _COMMANDS
except Exception:   # the manager is optional — the bot works without it
    _OPS_MENU = []


# ── Low-level HTTP ─────────────────────────────────────────────────────────────

def _get(method: str, **kwargs) -> dict:
    if not TELEGRAM_BOT_TOKEN:
        return {}
    try:
        r = requests.get(f"{_base()}/{method}", timeout=35, **kwargs)
        if not r.ok and method == "getUpdates" and r.status_code == 409:
            listener_state["error"] = ("Another copy of this bot is already reading messages "
                                       "(a second dashboard or a webhook) — close it")
        return r.json() if r.ok else {}
    except Exception as exc:
        logger.debug(f"Telegram GET {method}: {type(exc).__name__}")
        return {}


def _post(method: str, **kwargs) -> dict:
    if not TELEGRAM_BOT_TOKEN:
        return {}
    try:
        r = requests.post(f"{_base()}/{method}", timeout=10, **kwargs)
        if not r.ok and r.status_code == 400 and "parse entities" in r.text:
            # Unescaped '<'/'&' in a keyword, title or error — resend as plain text.
            from telegram_bot import _as_plain_text
            retry = _as_plain_text(kwargs)
            if retry is not None:
                r = requests.post(f"{_base()}/{method}", timeout=10, **retry)
        return r.json() if r.ok else {}
    except Exception as exc:
        logger.debug(f"Telegram POST {method}: {type(exc).__name__}")
        return {}


def _reply(chat_id: int | str, text: str, parse_mode: str = "HTML",
           disable_preview: bool = True) -> None:
    _post("sendMessage", json={
        "chat_id":                  chat_id,
        "text":                     text,
        "parse_mode":               parse_mode,
        "disable_web_page_preview": disable_preview,
    })


# ── Command listener ───────────────────────────────────────────────────────────

async def start_listener(
    get_status:    Callable[[], dict],
    trigger_run:   Callable[[int, bool], Awaitable[None]],
    trigger_short: Callable[[str], Awaitable[None]],
    get_analytics: Callable[[], dict],
    trigger_stop:  Callable[[], None],
    get_schedule:  Callable[[], dict],
    get_review_queue: Callable[[], list] | None = None,
    trigger_approve:  Callable[[str], Awaitable[dict]] | None = None,
    trigger_reject:   Callable[[str], Awaitable[dict]] | None = None,
    trigger_ask:      Callable[[str], Awaitable[str]] | None = None,
) -> None:
    """
    Long-poll Telegram and dispatch commands.
    Call as an asyncio background task from dashboard.py startup.
    """
    if not TELEGRAM_BOT_TOKEN:
        logger.info("TELEGRAM_BOT_TOKEN not set — command listener disabled.")
        listener_state.update(running=False, bot=None, error="TELEGRAM_BOT_TOKEN is not set")
        return

    me = await asyncio.to_thread(_get, "getMe")
    if not me.get("ok"):
        logger.warning("Telegram: the bot token was rejected — check TELEGRAM_BOT_TOKEN in Settings")
        listener_state.update(running=False, bot=None, error="Telegram rejected the bot token")
        return
    listener_state.update(running=True, bot=(me.get("result") or {}).get("username"), error=None)
    # A webhook set elsewhere makes getUpdates fail with 409 — polling needs it off.
    await asyncio.to_thread(_post, "deleteWebhook", json={"drop_pending_updates": False})
    # Register menu commands with Telegram
    await asyncio.to_thread(_post, "setMyCommands", json={"commands": _COMMANDS})
    logger.info(f"Telegram command listener started (@{listener_state['bot']}).")

    # Persist the update offset: Telegram re-delivers every update that wasn't
    # confirmed by a later getUpdates call, so after a restart the last
    # command (e.g. /run) used to be executed a second time.
    def _load_offset() -> int:
        try:
            import state_store
            return int((state_store.load("telegram_offset", {}) or {}).get("offset", 0))
        except Exception:
            return 0

    def _save_offset(value: int) -> None:
        try:
            import state_store
            state_store.save("telegram_offset", {"offset": value})
        except Exception:
            pass

    offset = _load_offset()
    while True:
        try:
            data = await asyncio.to_thread(
                _get, "getUpdates",
                params={
                    "offset":           offset,
                    "timeout":          25,
                    "allowed_updates":  ["message", "callback_query"],
                },
            )
            if not data.get("ok"):
                # Rejected token, 409 (another copy of the bot is polling) or
                # network trouble: back off instead of spinning.
                await asyncio.sleep(5)
                continue
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                await asyncio.to_thread(_save_offset, offset)   # before acting on it
                if update.get("callback_query"):
                    # AI Manager Approve / Deny buttons (checks the chat id itself)
                    try:
                        from ops.telegram import handle_callback
                        _background(handle_callback(update["callback_query"], TELEGRAM_CHAT_ID, _post))
                    except Exception as exc:
                        logger.debug(f"Telegram callback ignored: {exc}")
                    continue
                msg     = update.get("message", {})
                text    = msg.get("text", "").strip()
                chat_id = msg.get("chat", {}).get("id")
                if not text or not chat_id:
                    continue
                if str(chat_id) != str(TELEGRAM_CHAT_ID).strip():
                    chat = msg.get("chat", {})
                    from datetime import datetime as _dt
                    recent_unknown_chats[str(chat_id)] = {
                        "name": chat.get("username") or " ".join(
                            x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("title") or "",
                        "type": chat.get("type"), "at": _dt.now().isoformat(timespec="seconds")}
                    while len(recent_unknown_chats) > 5:
                        recent_unknown_chats.pop(next(iter(recent_unknown_chats)))
                    # Setup help: answer /start in a private chat ONCE with that chat's id, so
                    # the owner can paste it into Settings. Commands are still never accepted.
                    if (text.split()[0].split("@")[0] == "/start" and chat.get("type") == "private"
                            and str(chat_id) not in _told_chat_id):
                        _told_chat_id.add(str(chat_id))
                        await asyncio.to_thread(_reply, chat_id,
                                                f"👋 Your chat ID is <code>{chat_id}</code>.\n"
                                                "To control ytauto from this chat, paste it into the dashboard: "
                                                "⚙ Settings → Telegram chat ID → Save.")
                    # Otherwise stay silent to strangers (a reply confirms the bot is live
                    # and lets anyone make it send messages); just log it.
                    logger.warning(f"Telegram: ignored message from unauthorized chat {chat_id}")
                    continue
                await _dispatch(
                    text, chat_id,
                    get_status, trigger_run, trigger_short,
                    get_analytics, trigger_stop, get_schedule,
                    get_review_queue, trigger_approve, trigger_reject,
                    trigger_ask,
                )
        except asyncio.CancelledError:
            logger.info("Telegram command listener stopped.")
            listener_state["running"] = False
            raise
        except Exception as exc:
            logger.debug(f"Telegram poll loop error: {exc}")
            await asyncio.sleep(5)


async def _dispatch(
    text: str,
    chat_id: int | str,
    get_status:    Callable,
    trigger_run:   Callable,
    trigger_short: Callable,
    get_analytics: Callable,
    trigger_stop:  Callable,
    get_schedule:  Callable,
    get_review_queue: Callable | None = None,
    trigger_approve:  Callable | None = None,
    trigger_reject:   Callable | None = None,
    trigger_ask:      Callable | None = None,
) -> None:
    try:
        from ops import telegram as _ops_tg
        if _ops_tg.is_ops(text):
            # Plain messages and the AI Manager's commands; run in the background so a long
            # answer never blocks the polling loop.
            _background(_ops_tg.handle(text, chat_id, _reply, _post))
            return
    except ImportError:
        pass
    parts = text.split()
    raw_cmd = parts[0].lower().lstrip("/").split("@")[0]
    args = parts[1:]

    if raw_cmd == "start":
        _reply(chat_id,
            "🤖 <b>ytauto Bot Ready!</b>\n\n"
            "I control your YouTube automation pipeline.\n"
            "Send /help to see all commands.\n\n"
            "<i>Only authorized for your chat ID.</i>")

    elif raw_cmd == "help":
        _reply(chat_id,
            "📋 <b>Available Commands</b>\n\n"
            "🧭 <b>AI Manager</b> — just send a normal message to talk to it\n"
            "/m &lt;text&gt; — Talk to the AI Manager\n"
            "/brief — Today's brief · /report [channel] — Weekly or channel report\n"
            "/health — System health check · /approvals — Actions waiting for you\n"
            "/newchat — Start a new conversation\n\n"
            "/status — Pipeline status\n"
            "/run [N] [dry] — Start pipeline\n"
            "  e.g. <code>/run 2</code> or <code>/run 1 dry</code>\n"
            "/stop — Stop after current video\n"
            "/stats — Channel analytics\n"
            "/channels — All your channels: stats, latest uploads, pipeline status\n"
            "/videos — Recent 5 videos\n"
            "/shorts — All generated Shorts\n"
            "/short &lt;keyword&gt; — Make a Short\n"
            "  e.g. <code>/short chatgpt tips</code>\n"
            "/schedule — Current schedule\n"
            "/review — Videos held by the Quality Gate\n"
            "/approve &lt;slug&gt; — Approve a held video and upload it\n"
            "/reject &lt;slug&gt; — Reject a held video (stays unpublished)\n"
            "/ask &lt;question&gt; — Ask the growth intelligence layer\n"
            "/meditate [minutes] [theme] — Make a meditation video\n"
            "  e.g. <code>/meditate 60 rain_sleep</code>\n"
            "/help — This message")

    elif raw_cmd == "status":
        s = get_status()
        running = s.get("running", False)
        kw = s.get("current_keyword", "")
        vcount = len(s.get("videos", []))
        shorts = sum(1 for v in s.get("videos", []) if v.get("has_short"))
        state_line = "🟢 <b>Running</b>" if running else "⚪ Idle"
        msg = (f"📊 <b>Pipeline Status</b>\n\n"
               f"State: {state_line}\n"
               f"Videos produced: <b>{vcount}</b>\n"
               f"Shorts generated: <b>{shorts}</b>")
        if kw:
            msg += f"\n\n⏳ Working on:\n<i>{kw}</i>"
        _reply(chat_id, msg)

    elif raw_cmd == "run":
        count = 1
        dry_run = False
        for a in args:
            if a.isdigit():
                count = min(int(a), 5)
            elif a.lower() in ("dry", "dryrun", "dry-run", "test"):
                dry_run = True
        s = get_status()
        if s.get("running"):
            _reply(chat_id, "⚠️ Pipeline is already running.\nUse /stop to finish after current video.")
        else:
            mode = " <i>(dry run — no upload)</i>" if dry_run else ""
            _reply(chat_id,
                f"🚀 <b>Pipeline starting!</b>{mode}\n"
                f"📹 Videos queued: <b>{count}</b>\n"
                f"⏳ Est. time: ~{count * 15} min")
            await trigger_run(count, dry_run)

    elif raw_cmd == "meditate":
        import runcontrol
        from meditation.themes import THEMES
        minutes = next((float(a) for a in args if a.replace(".", "", 1).isdigit()), None)
        theme = next((a for a in args if a in THEMES), None)
        if runcontrol.lock_holder(runcontrol.MEDITATION_LOCK_FILE):
            _reply(chat_id, "⏳ A meditation video is already rendering.")
        else:
            from web import meditation as _wm
            if _wm._proc["running"]:
                _reply(chat_id, "⏳ A meditation video is already rendering.")
            else:
                _wm._proc["running"] = True
                asyncio.create_task(_wm._run_task(1, minutes, theme, False))
                _reply(chat_id, "🧘 <b>Meditation video started</b>\n"
                                f"{int(minutes) if minutes else 'target'} min · {theme or 'rotating theme'}\n"
                                "You'll get a message when it's scheduled.\n"
                                f"Themes: <code>{' '.join(THEMES)}</code>")

    elif raw_cmd == "stop":
        trigger_stop()
        _reply(chat_id,
            "🛑 <b>Stop requested.</b>\n"
            "Pipeline will finish the current video then halt.")

    elif raw_cmd == "channels":
        import html
        import channels as _ch
        try:
            data = await asyncio.to_thread(_ch.overview, False)
        except Exception as exc:
            _reply(chat_id, f"Could not load channels: {html.escape(str(exc))[:200]}")
            return
        if not data["channels"]:
            _reply(chat_id, "No YouTube channels connected yet — add one on the dashboard's Account page.")
            return
        lines = [f"📺 <b>Your channels</b> ({data['totals']['channels']})"]
        for c in data["channels"]:
            lv = c.get("live") or {}
            roles = ", ".join("🧘 Meditation" if r == "meditation" else "▶ Main" for r in c["roles"]) or "unused"
            lines.append(f"\n<b>{html.escape(lv.get('title') or c['title'])}</b> — {roles}")
            if c.get("error"):
                lines.append(f"⚠️ {html.escape(c['error'])}")
            if lv:
                lines.append(f"👥 {lv['subscribers']:,} · 👁 {lv['views']:,} · 🎬 {lv['videos']:,}")
                for v in lv.get("recent", [])[:2]:
                    lines.append(f"• {html.escape(v['title'][:60])} — {v['views']:,} 👁")
            for p in (c.get("pipelines") or {}).values():
                if p["waiting"] or p["scheduled"]:
                    lines.append(f"⏳ {p['waiting']} waiting for approval · 📅 {p['scheduled']} scheduled")
        t = data["totals"]
        lines.append(f"\n<b>Total:</b> {t['subscribers']:,} subscribers · {t['views']:,} views")
        _reply(chat_id, "\n".join(lines))

    elif raw_cmd == "stats":
        analytics = get_analytics()
        if not analytics or analytics.get("connected") is False:
            _reply(chat_id,
                "📈 Analytics not available.\n"
                "Make sure YouTube is connected in the dashboard.")
            return
        s   = analytics.get("summary", {})
        ypp = analytics.get("ypp", {})
        wh  = ypp.get("watch_hours", 0)
        sub = ypp.get("subscribers", 0)
        _reply(chat_id,
            f"📈 <b>Channel Analytics (28 days)</b>\n\n"
            f"👁  Views:       <b>{s.get('total_views',0):,}</b>\n"
            f"⏱  Watch hours: <b>{s.get('watch_hours',0):.1f}h</b>\n"
            f"👥 Subscribers: <b>{s.get('subscribers',0):,}</b>\n"
            f"💰 Est. revenue: <b>${s.get('estimated_revenue',0):.2f}</b>\n\n"
            f"🏆 <b>YPP Progress</b>\n"
            f"  Watch: {wh:.0f} / 4000h  ({min(100,wh/40):.0f}%)\n"
            f"  Subs:  {sub} / 1000  ({min(100,sub/10):.0f}%)")

    elif raw_cmd == "videos":
        s = get_status()
        videos = s.get("videos", [])[:5]
        if not videos:
            _reply(chat_id, "🎬 No videos yet.\nUse /run to start the pipeline.")
            return
        lines = ["🎬 <b>Recent Videos</b>\n"]
        for v in videos:
            kw = (v.get("keyword") or v.get("slug") or "?")[:55]
            vid_id = v.get("video_id")
            short  = " ⚡" if v.get("has_short") else ""
            if vid_id:
                lines.append(f"• <a href='https://youtu.be/{vid_id}'>{kw}</a>{short}")
            else:
                lines.append(f"• {kw} <i>(not uploaded)</i>{short}")
        _reply(chat_id, "\n".join(lines))

    elif raw_cmd == "shorts":
        s = get_status()
        videos = s.get("videos", [])
        shorts = [v for v in videos if v.get("has_short")]
        if not shorts:
            _reply(chat_id,
                "⚡ No Shorts generated yet.\n"
                "Use <code>/short &lt;keyword&gt;</code> to create one.")
            return
        lines = [f"⚡ <b>Generated Shorts ({len(shorts)})</b>\n"]
        for v in shorts[:10]:
            kw  = (v.get("keyword") or v.get("slug") or "?")[:55]
            sid = v.get("short_video_id")
            if sid:
                lines.append(f"• <a href='https://youtube.com/shorts/{sid}'>{kw}</a>")
            else:
                lines.append(f"• {kw} <i>(generated, not uploaded)</i>")
        _reply(chat_id, "\n".join(lines))

    elif raw_cmd == "short":
        if not args:
            _reply(chat_id,
                "Usage: <code>/short &lt;keyword or slug&gt;</code>\n"
                "Example: <code>/short chatgpt tips 2025</code>\n\n"
                "Use /videos to see available video keywords.")
            return
        keyword_or_slug = " ".join(args)
        _reply(chat_id,
            f"⚡ Generating Short for:\n<i>{keyword_or_slug[:60]}</i>\n\n"
            "You'll get a notification when it's done.")
        await trigger_short(keyword_or_slug)

    elif raw_cmd == "schedule":
        sc = get_schedule()
        enabled = sc.get("enabled", False)
        time_   = sc.get("time", "09:00")
        count   = sc.get("count", 1)
        status  = "🟢 Enabled" if enabled else "🔴 Disabled"
        _reply(chat_id,
            f"⏰ <b>Schedule Config</b>\n\n"
            f"Status: {status}\n"
            f"Daily time: <code>{time_}</code>\n"
            f"Videos/run: <b>{count}</b>\n\n"
            f"<i>Change in the dashboard → Schedule section.</i>")

    elif raw_cmd == "review":
        if not get_review_queue:
            _reply(chat_id, "⚠️ Review queue not available.")
            return
        queue = get_review_queue()
        if not queue:
            _reply(chat_id, "✅ Nothing held for review right now.")
            return
        lines = [f"⏸ <b>Held for Review ({len(queue)})</b>\n"]
        for v in queue[:10]:
            lines.append(
                f"• <b>{v['slug']}</b> — quality {v.get('quality_score', '?')}\n"
                f"  <i>{(v.get('title') or v['keyword'])[:60]}</i>"
            )
        lines.append("\nUse <code>/approve &lt;slug&gt;</code> or <code>/reject &lt;slug&gt;</code>")
        _reply(chat_id, "\n".join(lines))

    elif raw_cmd == "approve":
        if not trigger_approve:
            _reply(chat_id, "⚠️ Approve action not available.")
            return
        if not args:
            _reply(chat_id, "Usage: <code>/approve &lt;slug&gt;</code>\nSee /review for the list.")
            return
        slug = args[0]
        result = await trigger_approve(slug)
        if result.get("error"):
            _reply(chat_id, f"❌ {result['error']}")
        else:
            _reply(chat_id, f"✅ Approved and uploading: <b>{slug}</b>")

    elif raw_cmd == "ask":
        if not trigger_ask:
            _reply(chat_id, "⚠️ Growth intelligence not available.")
            return
        if not args:
            _reply(chat_id,
                "Usage: <code>/ask &lt;question&gt;</code>\n\n"
                "Examples:\n"
                "<code>/ask what should I publish tomorrow</code>\n"
                "<code>/ask what title pattern gets the best CTR</code>\n"
                "<code>/ask which competitors are exploding today</code>")
            return
        question = " ".join(args)
        answer = await trigger_ask(question)
        _reply(chat_id, f"🧠 <b>Growth Intelligence</b>\n\n{answer}")

    elif raw_cmd == "reject":
        if not trigger_reject:
            _reply(chat_id, "⚠️ Reject action not available.")
            return
        if not args:
            _reply(chat_id, "Usage: <code>/reject &lt;slug&gt;</code>\nSee /review for the list.")
            return
        slug = args[0]
        result = await trigger_reject(slug)
        if result.get("error"):
            _reply(chat_id, f"❌ {result['error']}")
        else:
            _reply(chat_id, f"🚫 Rejected: <b>{slug}</b>")

    else:
        _reply(chat_id,
            f"❓ Unknown command: <code>/{raw_cmd}</code>\n"
            "Send /help for the command list.")
