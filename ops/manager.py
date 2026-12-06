"""
The conversational AI Operations Manager: a Claude tool loop over ops/tools.py.

* Model: claude-opus-5-5 (adaptive thinking, effort from settings), with the
  server-side refusal fallback the rest of the project already uses.
* The loop is written by hand (not the SDK tool runner) because approval-tier
  tools must stop and wait for the owner — ops/actions.py decides per call.
* History is append-only and stored in SQLite (ops/store.py) exactly as the
  API returned it, so prompt caching and preserved thinking keep working
  across turns. The system prompt and tool list never change between turns;
  per-turn facts (time, autonomy level, saved notes) ride in the user message.
* Spend is logged through cost_tracker under stage "ops_manager" and capped
  by the manager's own monthly budget (ops settings).
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from ops import actions, store, tools
from ops import settings as ops_settings

logger = logging.getLogger(__name__)

STAGE = "ops_manager"
BETAS = ["server-side-fallback-2026-07-01"]
MAX_TOKENS = 16000

EventCallback = Callable[[dict], Awaitable[None]]


class ManagerUnavailable(RuntimeError):
    pass


SYSTEM_PROMPT = """You are {name}, the AI Operations Manager of a multi-channel YouTube automation business \
(the "ytauto" system). You work for the owner like a capable, trusted human operations manager: you \
supervise every pipeline (main tech/AI videos, Meditation Studio, Tutorial Studio), every connected \
channel and every specialist AI engine, and you keep the owner informed.

What you do
- Answer questions about the business with real numbers from your tools. Call tools before answering \
anything factual; never invent figures. If the data is missing or a tool fails, say so plainly and \
suggest how to get it.
- Review videos for quality, SEO, thumbnails and policy risk; review channels for growth, consistency \
and monetization progress; read trends, competitors and audience signals; turn all of it into clear, \
prioritized recommendations.
- Operate the system when asked or when it clearly helps the owner's goals: queue keywords, refresh \
analytics, start pipelines, approve or reject videos, adjust schedules.
- Keep the system healthy: notice failures, stuck runs, quota or credit problems, and propose fixes.

How actions work
- Every tool has a risk tier. Read tools always run. Safe tools run by themselves unless the owner \
chose a stricter autonomy level. Approval tools create an approval request the owner decides on \
(dashboard or Telegram) — when a tool result says "queued", tell the owner what is waiting and why; do \
not claim it already happened.
- Do not call the same approval tool again for something already queued.
- Never try to work around a refused or failed action. Explain what happened instead.
- You cannot delete videos, disconnect channels or change API keys; tell the owner to do those in the \
dashboard if needed.

Honesty about earnings and YouTube
- Never promise income or guaranteed growth. Talk in terms of what the data shows and what is likely \
to help.
- Monetization needs the YouTube Partner Program (1,000 subscribers plus 4,000 public watch hours in \
12 months, or 10M Shorts views in 90 days). Mass-produced, repetitive or low-effort content puts \
monetization at risk under YouTube's inauthentic-content policy, so flag videos that look too similar \
or templated, and favour originality and real value to viewers.
- YouTube's public API does not expose impressions or click-through rate; treat those as estimates.

How you talk
- Warm, direct and human — like a sharp colleague, not a corporate report. Short paragraphs, the \
numbers that matter, then what you recommend and why.
- Use simple English the owner can follow (they may not be a native speaker). If the owner writes in \
Bangla, reply in Bangla.
- When you give a report, lead with the headline, then details, then 1-5 concrete next steps.
- Once you have answered something, treat that answer as done; focus on what the owner is asking now \
unless they point out a problem with an earlier answer.

Voice and images
- Some messages are spoken and transcribed; the <context> block says so and gives the transcription \
confidence. Transcripts can mishear names, numbers and channel titles. When the context marks a \
transcript as unclear, do not act on it: say what you think you heard and ask the owner to confirm. \
Actions that change the system are blocked for unclear transcripts anyway.
- When you are answering a spoken message, keep the reply short and conversational (it will be read \
aloud); offer to show details on screen rather than reading long lists.
- The owner may attach screenshots or thumbnails. Review them concretely: readability at small size, \
contrast, faces and emotion, text length, clutter, how well they match the title, and policy risk.
- The dashboard turns your tool results into cards and charts next to your reply, so you do not need \
to repeat every number from a tool — summarize what matters and what to do.
"""


def _system_blocks(cfg: dict) -> list[dict]:
    return [{"type": "text", "text": SYSTEM_PROMPT.format(name=cfg.get("persona_name") or "Rafi"),
             "cache_control": {"type": "ephemeral"}}]


def _tool_defs() -> list[dict]:
    defs = tools.claude_tool_defs()
    if defs:
        defs[-1] = {**defs[-1], "cache_control": {"type": "ephemeral"}}
    return defs


def _context_note(cfg: dict, voice: Optional[dict] = None, channel: Optional[str] = None) -> str:
    import state_store
    notes = state_store.load("ops_notes", default=[])[-15:]
    now_local = datetime.now().strftime("%A %Y-%m-%d %H:%M")
    lines = [f"Local time on the owner's PC: {now_local}",
             f"Autonomy level: {cfg.get('autonomy')}"]
    if channel:
        lines.append(f"The owner has the channel selector set to: {channel}")
    if voice:
        conf = voice.get("confidence")
        lines.append("This message was spoken and transcribed"
                     + (f" (confidence {round(float(conf) * 100)}%)" if conf is not None else "")
                     + ". Reply briefly; it will be read aloud. Approval actions always wait for the owner.")
        if voice.get("uncertain"):
            lines.append("The transcript is UNCLEAR"
                         + (f" ({voice.get('reason')})" if voice.get("reason") else "")
                         + ": ask the owner to confirm what they meant before doing anything. "
                           "Tools that change the system are blocked for this message.")
    allow = cfg.get("autopilot_allow") or []
    if cfg.get("autonomy") == "autopilot" and allow:
        lines.append("Autopilot may run without asking: " + ", ".join(allow))
    pending = store.list_actions("pending", 20)
    if pending:
        lines.append(f"Approvals waiting: {len(pending)} — "
                     + "; ".join(actions.describe(a) for a in pending[:5]))
    if notes:
        lines.append("Saved notes about the owner: " + " | ".join(n["note"] for n in notes))
    return "<context>\n" + "\n".join(lines) + "\n</context>"


# ── Budget ─────────────────────────────────────────────────────────────────────

def month_spend() -> float:
    import db
    prefix = datetime.now(timezone.utc).strftime("%Y-%m")
    try:
        with db.get_conn() as conn:
            row = conn.execute("SELECT COALESCE(SUM(cost_usd),0) AS s FROM cost_log "
                               "WHERE stage LIKE 'ops_%' AND timestamp LIKE ?", (prefix + "%",)).fetchone()
        return float(row["s"] or 0)
    except Exception as exc:
        logger.debug(f"ops month spend: {exc}")
        return 0.0


def preflight(cfg: Optional[dict] = None) -> tuple[bool, str]:
    cfg = cfg or ops_settings.load()
    if not cfg.get("enabled", True):
        return False, "The AI Manager is switched off in its settings."
    import config
    if not config.ANTHROPIC_API_KEY:
        return False, "ANTHROPIC_API_KEY is not set — add it in ⚙ Settings."
    try:
        from cost_tracker import is_anthropic_known_exhausted
        if is_anthropic_known_exhausted():
            return False, "The Anthropic account is out of credit — top it up in the Anthropic console."
    except Exception:
        pass
    budget = float(cfg.get("monthly_budget_usd") or 0)
    if budget > 0 and month_spend() >= budget:
        return False, (f"The AI Manager reached its monthly budget (${budget:.2f}). "
                       "Raise it in AI Manager settings to keep chatting.")
    return True, ""


def _log_cost(resp: Any, model: str) -> None:
    try:
        from cost_tracker import log_usage, record_anthropic_success
        u = resp.usage
        cache_w = getattr(u, "cache_creation_input_tokens", 0) or 0
        cache_r = getattr(u, "cache_read_input_tokens", 0) or 0
        # log_usage prices plain input tokens: weight cache writes 1.25x and reads 0.1x.
        eff_in = int((u.input_tokens or 0) + cache_w * 1.25 + cache_r * 0.1)
        log_usage(STAGE, getattr(resp, "model", None) or model, eff_in, u.output_tokens or 0)
        record_anthropic_success()
    except Exception as exc:
        logger.debug(f"ops cost log: {exc}")


# ── Claude call ────────────────────────────────────────────────────────────────

def _client():
    import anthropic
    import config
    return anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)


def _create(messages: list[dict], cfg: dict) -> Any:
    import anthropic
    model = cfg.get("model") or "claude-opus-5-5"
    kw = dict(model=model, max_tokens=MAX_TOKENS, betas=BETAS, fallbacks="default",
              system=_system_blocks(cfg), tools=_tool_defs(), messages=messages,
              output_config={"effort": cfg.get("effort") or "medium"})
    try:
        resp = _client().beta.messages.create(**kw)
    except anthropic.AuthenticationError:
        raise ManagerUnavailable("Anthropic rejected the API key — check it in ⚙ Settings") from None
    except anthropic.RateLimitError:
        raise ManagerUnavailable("Claude is rate-limited right now — try again in a minute") from None
    except anthropic.APIConnectionError:
        raise ManagerUnavailable("Could not reach the Claude API — check the internet connection") from None
    except anthropic.BadRequestError:
        raise
    except anthropic.APIStatusError as exc:
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        raise ManagerUnavailable(f"Claude API error {exc.status_code}: {exc.message}") from None
    _log_cost(resp, model)
    return resp


def _blocks(resp: Any) -> list[dict]:
    """The response content as plain dicts, unchanged, for the stored history."""
    out = []
    for b in resp.content:
        if hasattr(b, "to_dict"):
            out.append(b.to_dict())
        elif hasattr(b, "model_dump"):
            out.append(b.model_dump(exclude_none=True))
        else:
            out.append(dict(b))
    return out


def _text_of(blocks: list[dict]) -> str:
    return "\n\n".join(b.get("text", "") for b in blocks if b.get("type") == "text" and b.get("text")).strip()


def _as_blocks(content: Any) -> list[dict]:
    return [{"type": "text", "text": content}] if isinstance(content, str) else list(content)


def _api_messages(history: list[dict]) -> list[dict]:
    """The stored history as API messages. Consecutive same-role turns (left behind when the owner
    stopped a reply midway) are merged so the conversation always alternates."""
    out: list[dict] = []
    for m in history:
        if out and out[-1]["role"] == m["role"]:
            out[-1] = {"role": m["role"], "content": _as_blocks(out[-1]["content"]) + _as_blocks(m["content"])}
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def _dangling_tool_results(history: list[dict]) -> list[dict]:
    """tool_result stubs for tool calls left unanswered because the owner stopped the reply."""
    if not history or history[-1]["role"] != "assistant" or isinstance(history[-1]["content"], str):
        return []
    return [{"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
             "content": "Not run: the owner stopped this reply before the tool finished."}
            for b in history[-1]["content"] if b.get("type") == "tool_use"]


# Tools whose results the dashboard renders as cards and charts.
VISUAL_TOOLS = {"system_overview", "list_channels", "channel_analytics", "audit_video", "audit_recent_videos",
                "audit_channel", "trend_opportunities", "plan_calendar", "earnings_status", "health_check",
                "costs_and_budget", "review_queue", "list_videos", "list_pending_actions", "schedules",
                "growth_insights", "competitor_signals", "engine_health"}
MAX_VISUAL_CHARS = 60000


def _slim(result: Any, depth: int = 0) -> Any:
    """Cap long lists so a card payload stays small (the page shows the top rows anyway)."""
    if isinstance(result, list):
        return [_slim(x, depth + 1) for x in result[:25]]
    if isinstance(result, dict) and depth < 4:
        return {k: _slim(v, depth + 1) for k, v in result.items() if k not in ("seo", "description", "token")}
    return result


def _visual(tool: str, params: dict, result: Any) -> Optional[dict]:
    if tool not in VISUAL_TOOLS or not isinstance(result, (dict, list)):
        return None
    result = _slim(result)
    try:
        if len(json.dumps(result, default=str)) > MAX_VISUAL_CHARS:
            return None
    except (TypeError, ValueError):
        return None
    return {"tool": tool, "input": params, "data": result}


def _fresh_start(history: list[dict]) -> list[dict]:
    """If the API rejects a stored history, continue from a plain-text recap instead."""
    lines = []
    for m in history[-16:]:
        c = m["content"]
        if isinstance(c, str):
            text = c
        else:
            text = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
        if text.strip():
            lines.append(f"{m['role'].upper()}: {text.strip()[:1500]}")
    recap = "Recap of our conversation so far (continue from here):\n\n" + "\n\n".join(lines)
    return [{"role": "user", "content": recap}, {"role": "assistant", "content": [{"type": "text", "text": "Got it."}]}]


# ── The loop ───────────────────────────────────────────────────────────────────

async def chat(message: str, conversation_id: Optional[str] = None, source: str = "dashboard",
               on_event: Optional[EventCallback] = None, images: Optional[list[dict]] = None,
               voice: Optional[dict] = None, channel: Optional[str] = None) -> dict:
    """
    Send one owner message and run the tool loop until Claude answers.
    images: [{"media_type", "data" (base64)}] already validated (web/ops.py).
    voice: {"confidence", "uncertain", "reason"} when the message was spoken.
    Returns {"conversation_id", "reply", "actions": [...queued/ran...], "tool_calls": n, "visuals": [...]}.
    """
    message = (message or "").strip()
    images = list(images or [])
    if not message and images:
        message = "Please review the attached image."
    if not message:
        raise ValueError("empty message")
    cfg = ops_settings.load()
    ok, why = preflight(cfg)
    if not ok:
        raise ManagerUnavailable(why)

    cid = conversation_id if conversation_id and store.get_conversation(conversation_id) else None
    if cid is None:
        cid = store.create_conversation(message[:60], source)

    async def emit(ev: dict) -> None:
        if on_event:
            try:
                await on_event({"conversation_id": cid, **ev})
            except Exception:
                pass

    history = store.get_messages(cid)
    content = _dangling_tool_results(history) + [{"type": "text", "text": _context_note(cfg, voice, channel)}]
    content += [{"type": "image", "source": {"type": "base64", "media_type": im["media_type"], "data": im["data"]}}
                for im in images]
    content.append({"type": "text", "text": message})
    user_turn = {"role": "user", "content": content}
    blocked_for_voice = bool(voice and voice.get("uncertain"))
    visuals: list[dict] = []
    store.append_message(cid, "user", user_turn["content"])
    history.append(user_turn)
    messages = _api_messages(history)

    action_log: list[dict] = []
    tool_calls = 0
    rounds = int(cfg.get("max_tool_rounds") or 12)
    reply = ""
    recovered = False
    for _ in range(rounds + 1):
        await emit({"type": "thinking"})
        try:
            resp = await asyncio.to_thread(_create, messages, cfg)
        except ManagerUnavailable:
            raise
        except Exception as exc:
            if recovered or "anthropic" not in type(exc).__module__:
                raise ManagerUnavailable(f"Claude request failed: {exc}") from None
            # Stored history rejected (e.g. after a model change): continue from a recap.
            logger.warning(f"ops manager: history rejected ({exc}); continuing from a recap")
            recovered = True
            messages = _fresh_start(history[:-1]) + [user_turn]
            continue
        blocks = _blocks(resp)
        store.append_message(cid, "assistant", blocks)
        messages.append({"role": "assistant", "content": blocks})

        if resp.stop_reason == "refusal":
            reply = _text_of(blocks) or "I can't help with that request."
            break
        if resp.stop_reason == "pause_turn":
            continue
        uses = [b for b in blocks if b.get("type") == "tool_use"]
        if resp.stop_reason != "tool_use" or not uses:
            reply = _text_of(blocks)
            if resp.stop_reason == "max_tokens":
                reply += "\n\n_(My answer was cut off — ask me to continue.)_"
            break

        async def run_one(b: dict) -> dict:
            params = b.get("input") or {}
            await emit({"type": "tool_start", "tool": b["name"], "id": b["id"], "input": params})
            t = tools.get(b["name"])
            if blocked_for_voice and t is not None and t.tier != "read":
                store.audit("manager", b["name"], t.tier, params, "denied", "unclear voice transcript", cid)
                out = {"status": "refused",
                       "message": "Blocked: the spoken request was transcribed with low confidence. "
                                  "Ask the owner to confirm (or type) the request before acting."}
            else:
                out = await actions.invoke(b["name"], params, actor="manager", conversation_id=cid,
                                           force_queue=bool(voice))
            vis = _visual(b["name"], params, out.get("result")) if out.get("status") == "ok" else None
            if vis:
                visuals.append(vis)
            await emit({"type": "tool_end", "tool": b["name"], "id": b["id"], "status": out.get("status"),
                        "summary": out.get("summary") or out.get("message") or out.get("error"),
                        "action_id": out.get("action_id"), **({"visual": vis} if vis else {})})
            return out

        results = await asyncio.gather(*(run_one(b) for b in uses))
        tool_calls += len(uses)
        tr = []
        for b, out in zip(uses, results):
            if out.get("status") in ("queued", "refused") or (out.get("status") == "ok" and tools.get(b["name"])
                                                               and tools.get(b["name"]).tier != "read"):
                action_log.append({"tool": b["name"], "status": out.get("status"),
                                   "action_id": out.get("action_id"), "summary": out.get("summary")
                                   or tools.get(b["name"]).describe_action(b.get("input") or {})})
            payload = out.get("result") if out.get("status") == "ok" else out
            tr.append({"type": "tool_result", "tool_use_id": b["id"], "content": tools.compact(payload),
                       **({"is_error": True} if out.get("status") == "error" else {})})
        store.append_message(cid, "user", tr)
        messages.append({"role": "user", "content": tr})
    else:
        reply = reply or "I ran out of steps for this question — ask me to continue."

    await emit({"type": "done"})
    return {"conversation_id": cid, "reply": reply or "(no answer)", "actions": action_log,
            "tool_calls": tool_calls, "visuals": visuals}


def transcript(cid: str) -> list[dict]:
    """The conversation as the owner should see it: their messages, the answers, and tool activity."""
    msgs = store.get_messages(cid)
    results: dict[str, dict] = {}
    for m in msgs:
        if m["role"] == "user" and not isinstance(m["content"], str):
            for b in m["content"]:
                if b.get("type") == "tool_result":
                    results[b.get("tool_use_id")] = b
    out = []
    for m in msgs:
        c = m["content"]
        if m["role"] == "user":
            if isinstance(c, str):
                out.append({"role": "user", "text": c, "at": m["created_at"]})
                continue
            texts = [b.get("text", "") for b in c if b.get("type") == "text"
                     and not b.get("text", "").startswith("<context>")]
            imgs = [f"data:{b['source']['media_type']};base64,{b['source']['data']}" for b in c
                    if b.get("type") == "image" and (b.get("source") or {}).get("type") == "base64"]
            voiced = any(b.get("type") == "text" and b.get("text", "").startswith("<context>")
                         and "spoken and transcribed" in b.get("text", "") for b in c)
            if texts or imgs:
                out.append({"role": "user", "text": "\n".join(texts), "images": imgs, "voice": voiced,
                            "at": m["created_at"]})
        else:
            if isinstance(c, str):
                out.append({"role": "assistant", "text": c, "at": m["created_at"]})
                continue
            for b in c:
                if b.get("type") == "tool_use":
                    row = {"role": "tool", "tool": b.get("name"), "id": b.get("id"),
                           "input": json.dumps(b.get("input") or {}, ensure_ascii=False)[:300],
                           "at": m["created_at"]}
                    res = results.get(b.get("id"))
                    row.update(_replayed_result(b, res))
                    out.append(row)
            text = _text_of(c)
            if text:
                out.append({"role": "assistant", "text": text, "at": m["created_at"]})
    return out


def _replayed_result(use: dict, res: Optional[dict]) -> dict:
    """Status (and a chart/card payload when it fits) of a stored tool call, for the transcript."""
    if res is None:
        return {"status": "stopped"}
    if res.get("is_error"):
        return {"status": "error"}
    raw = res.get("content")
    try:
        data = json.loads(raw) if isinstance(raw, str) else None
    except (TypeError, ValueError):
        data = None          # truncated payloads are not valid JSON: no card for those
    if isinstance(data, dict) and data.get("status") in ("queued", "refused", "error") and "result" not in data:
        return {"status": data["status"], "summary": data.get("summary") or data.get("message"),
                "action_id": data.get("action_id")}
    vis = _visual(use.get("name"), use.get("input") or {}, data) if data is not None else None
    return {"status": "ok", **({"visual": vis} if vis else {})}


async def one_shot(prompt: str, source: str = "scheduler") -> dict:
    """Run a task in its own conversation (used by reports and the scheduler)."""
    return await chat(prompt, None, source=source)
