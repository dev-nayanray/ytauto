"""
The tools the AI Operations Manager can call.

Every tool has a risk tier:
  read      looks at data only — always allowed
  safe      changes something harmless and reversible (refresh analytics, queue
            a keyword, scan competitors) — runs by itself from autonomy "approve" up
  approval  changes what gets made or published, or spends real money (start a
            pipeline, upload/approve/reject a video, change a schedule) — waits
            for a human unless the user allow-listed it for autopilot

Destructive operations (deleting videos, disconnecting channels, changing API
keys or OAuth logins) are deliberately not tools at all.

Tools reuse the dashboard's own route handlers wherever one exists, so the
manager gets exactly the same guards (run locks, path checks, quota checks)
as a person clicking the button.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

TIERS = ("read", "safe", "approval")
MAX_RESULT_CHARS = 14000


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    tier: str
    handler: Callable[..., Any]
    summarize: Optional[Callable[[dict], str]] = None   # human text for an approval card
    tags: list[str] = field(default_factory=list)

    def describe_action(self, params: dict) -> str:
        if self.summarize:
            try:
                return self.summarize(params)
            except Exception:
                pass
        return f"{self.name}({json.dumps(params, ensure_ascii=False)})"


REGISTRY: dict[str, Tool] = {}


def register(name: str, description: str, tier: str, properties: Optional[dict] = None,
             required: Optional[list[str]] = None, summarize: Optional[Callable[[dict], str]] = None):
    if tier not in TIERS:
        raise ValueError(f"bad tier {tier}")

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
        if required:
            schema["required"] = required
        REGISTRY[name] = Tool(name=name, description=description, input_schema=schema,
                              tier=tier, handler=fn, summarize=summarize)
        return fn
    return deco


def get(name: str) -> Optional[Tool]:
    load_all()
    return REGISTRY.get(name)


_loaded = {"done": False}


def load_all() -> None:
    """Import the modules that register more tools (auditor, reports, watchdog, scheduler)."""
    if _loaded["done"]:
        return
    _loaded["done"] = True
    for mod in ("ops.auditor", "ops.reports", "ops.scheduler", "ops.watchdog"):
        try:
            __import__(mod)
        except ImportError as exc:
            logger.debug(f"ops tools: {mod} not available ({exc})")


def claude_tool_defs() -> list[dict]:
    """Tool definitions for the Messages API, in a stable order (keeps the prompt cache warm)."""
    load_all()
    defs = []
    for name in sorted(REGISTRY):
        t = REGISTRY[name]
        note = {"read": "Read-only.",
                "safe": "Safe action: runs immediately when autonomy allows.",
                "approval": "Needs the owner's approval: calling it creates an approval request "
                            "unless autopilot allows it."}[t.tier]
        defs.append({"name": t.name, "description": f"{t.description} [{note}]",
                     "input_schema": t.input_schema})
    return defs


async def call(name: str, params: dict) -> Any:
    """Run a tool handler (sync handlers run in a worker thread)."""
    t = get(name)
    if t is None:
        raise KeyError(f"unknown tool {name}")
    allowed = set(t.input_schema.get("properties", {}))
    clean = {k: v for k, v in (params or {}).items() if k in allowed}
    missing = [k for k in t.input_schema.get("required", []) if k not in clean]
    if missing:
        raise ValueError(f"missing required parameter(s): {', '.join(missing)}")
    if inspect.iscoroutinefunction(t.handler):
        return await t.handler(**clean)
    return await asyncio.to_thread(t.handler, **clean)


def compact(result: Any, limit: int = MAX_RESULT_CHARS) -> str:
    """Serialize a tool result for Claude, trimming very large payloads."""
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    if len(text) > limit:
        text = text[:limit] + f'... [truncated {len(text) - limit} chars — ask for a narrower query]'
    return text


# ── Helpers to reuse dashboard route handlers ─────────────────────────────────

class _Body:
    """Minimal stand-in for a Starlette Request: route handlers here only call .json()."""

    def __init__(self, body: Optional[dict] = None):
        self._body = body or {}

    async def json(self) -> dict:
        return self._body


async def route(fn: Callable[..., Awaitable[Any]], *args, body: Optional[dict] = None,
                pass_request: bool = False, **kwargs) -> dict:
    if pass_request:
        resp = await fn(_Body(body), *args, **kwargs)
    else:
        resp = await fn(*args, **kwargs)
    return decode(resp)


def decode(resp: Any) -> dict:
    """JSONResponse -> dict with ok=False and the HTTP status on errors."""
    status = getattr(resp, "status_code", 200)
    raw = getattr(resp, "body", b"")
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:
        data = {"raw": raw[:500].decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)[:500]}
    if status >= 400:
        return {"ok": False, "status": status, **(data if isinstance(data, dict) else {"data": data})}
    if isinstance(data, dict):
        data.setdefault("ok", True)
        return data
    return {"ok": True, "data": data}


def _base() -> Path:
    return Path(__file__).resolve().parent.parent


# ══════════════════════════════════════════════════════════════════════════════
# READ tools
# ══════════════════════════════════════════════════════════════════════════════

def running_pipelines() -> dict:
    import runcontrol
    out = {}
    for name, lock in (("main", runcontrol.LOCK_FILE), ("meditation", runcontrol.MEDITATION_LOCK_FILE),
                       ("tutorial", runcontrol.TUTORIAL_LOCK_FILE)):
        out[name] = runcontrol.lock_holder(lock)
    try:
        from web import core as _core
        if _core._running:
            out["main"] = out["main"] or "dashboard"
        out["current_keyword"] = _core._current_keyword or None
    except Exception:
        pass
    try:
        from web import meditation as _wm
        if _wm._proc.get("running"):
            out["meditation"] = out["meditation"] or "dashboard"
    except Exception:
        pass
    try:
        from web import tutorial as _wt
        if _wt._proc.get("running"):
            out["tutorial"] = out["tutorial"] or "dashboard"
    except Exception:
        pass
    return out


@register("system_overview",
          "One-shot overview of the whole system: health checks (config, database, Anthropic credit, "
          "YouTube quota, disk, budget), which pipelines are running, video counts per pipeline and "
          "status, review queue size and pending approvals. Start here.", "read")
async def system_overview() -> dict:
    from ops import inventory, store
    out: dict[str, Any] = {}
    try:
        from web import pipeline as _wp
        out["health"] = await route(_wp.health)
    except Exception as exc:
        out["health"] = {"error": str(exc)}
    out["running"] = running_pipelines()
    out["videos"] = await asyncio.to_thread(inventory.counts)
    out["pending_approvals"] = len(store.list_actions("pending"))
    try:
        from web import review as _wr
        q = await route(_wr.review_queue)
        out["review_queue"] = len(q.get("queue", []))
    except Exception as exc:
        out["review_queue"] = f"error: {exc}"
    return out


@register("list_channels",
          "Every connected YouTube channel: title, id, roles (main / meditation), subscribers, views, "
          "video count, connection problems, local pipeline counts and its identity profile summary.",
          "read", {"refresh": {"type": "boolean", "description": "Fetch live numbers instead of the 10-minute cache."}})
def list_channels(refresh: bool = False) -> dict:
    import channels
    data = channels.overview(refresh=bool(refresh))
    for ch in data.get("channels", []):
        ch.pop("token", None)
        try:
            prof = channels.load_profile(ch["id"])
            ch["profile"] = {k: prof.get(k) for k in ("name", "niche", "audience", "language", "tone",
                                                       "schedule", "seed_topics") if prof.get(k)}
        except Exception:
            pass
    return data


@register("list_videos",
          "List videos across all pipelines with status (in_progress, assembled, ready, held, scheduled, "
          "published, rejected), title, tags, thumbnail presence, YouTube id and performance numbers when synced.",
          "read",
          {"pipeline": {"type": "string", "enum": ["all", "main", "meditation", "tutorial"]},
           "status": {"type": "string", "enum": ["all", "in_progress", "assembled", "ready", "held",
                                                 "scheduled", "published", "rejected"]},
           "limit": {"type": "integer", "description": "Max rows (default 25)."}})
def list_videos(pipeline: str = "all", status: str = "all", limit: int = 25) -> dict:
    from ops import inventory
    items = inventory.list_videos(pipeline or "all", status or "all", max(1, min(int(limit or 25), 100)))
    for it in items:
        it.pop("dir", None)
        it.pop("thumbnail_path", None)
        it["tags"] = it.get("tags", [])[:8]
        if it.get("keyword"):
            it["keyword"] = str(it["keyword"])[:160]
    return {"count": len(items), "videos": items}


@register("get_video",
          "Full detail of one video by slug: metadata, status, Quality Gate history, chosen title/hook/"
          "thumbnail variants and performance.", "read",
          {"slug": {"type": "string"}}, ["slug"])
def get_video(slug: str) -> dict:
    from ops import inventory
    item = inventory.find(slug)
    if not item:
        return {"error": f"no video folder named {slug!r}"}
    item.pop("dir", None)
    try:
        import db
        item["gate_history"] = db.get_gate_history(slug, limit=3)
        for kind in ("title", "hook", "thumbnail"):
            chosen = [v for v in db.get_variants(slug, kind) if v.get("chosen")]
            if chosen:
                item[f"chosen_{kind}"] = {k: chosen[0].get(k) for k in ("content", "score", "category")}
    except Exception as exc:
        item["db_error"] = str(exc)
    return item


@register("review_queue",
          "Videos held by the Quality Gate (main) or waiting for approval (meditation), with scores and reasons.",
          "read", {"channel": {"type": "string", "description": "all (default), main, meditation or a channel id"}})
async def review_queue(channel: str = "all") -> dict:
    from web import review as _wr
    data = await route(_wr.review_queue, channel=channel or "all")
    slim = []
    for d in data.get("queue", []):
        slim.append({k: d.get(k) for k in ("slug", "source", "title", "quality_score", "reasons",
                                           "scores", "channel_id", "theme", "minutes") if d.get(k) is not None})
    return {"count": len(slim), "queue": slim}


@register("costs_and_budget",
          "Anthropic API spend: this month / this week / total, per stage and per model, average per video, "
          "and the monthly budget status.", "read")
def costs_and_budget() -> dict:
    import cost_tracker as ct
    s = ct.get_summary()
    s.pop("daily_this_month", None)
    top = sorted(s.get("by_stage", {}).items(), key=lambda kv: -kv[1])[:12]
    s["by_stage"] = dict(top)
    return {"summary": s, "budget": ct.check_budget(), "anthropic_exhausted": ct.is_anthropic_known_exhausted()}


@register("engine_health",
          "Health of every AI engine (Script Intelligence, Title AI, Thumbnail AI, Quality Gate, Learning Agent, ...): "
          "status, last run, recent calls and problems.", "read")
def engine_health() -> dict:
    import engine_registry
    data = engine_registry.get_all_engine_health()
    engines = data.get("engines", data)
    slim = {}
    if isinstance(engines, dict):
        for k, e in engines.items():
            if isinstance(e, dict):
                slim[k] = {kk: e.get(kk) for kk in ("label", "status", "last_run", "last_used", "calls_7d",
                                                    "detail", "message", "reason") if e.get(kk) is not None}
    return {"engines": slim, **{k: v for k, v in data.items() if k != "engines"}}


@register("goals",
          "Growth goals per channel (subscribers, views, watch hours, uploads ...) with progress and deadlines.",
          "read", {"channel": {"type": "string", "description": "Channel id or role; empty = all"}})
def goals_tool(channel: str = "") -> dict:
    import goals
    ch = channel or None
    return {"summary": goals.get_summary(ch), "goals": goals.load_goals(ch)[:40]}


@register("growth_insights",
          "Growth-intelligence summary for a channel: what to publish next, best title/hook patterns, trending "
          "thumbnail style, exploding competitors, low-competition opportunities, audience requests.",
          "read", {"channel": {"type": "string", "description": "Channel id or role; empty = main"}})
def growth_insights(channel: str = "") -> dict:
    import growth_intelligence
    return growth_intelligence.summary(channel or None)


@register("learning_insights",
          "What the Learning Agent has learned from real performance for a channel: best topics, best upload "
          "times and days, ideal length, and its recommendations.",
          "read", {"channel": {"type": "string", "description": "Channel id or role; empty = main"}})
def learning_insights(channel: str = "") -> dict:
    import agent_memory
    ch = channel or None
    return {"insights": agent_memory.get_insights(ch),
            "recommendations": agent_memory.get_recommendations(5, channel_id=ch),
            "top_topics": agent_memory.get_top_topics(8, channel_id=ch)}


@register("competitor_signals",
          "Competitor videos that are overperforming their own channel's normal (the real 'going viral' "
          "signal), with the analysed reasons.", "read",
          {"limit": {"type": "integer"}})
def competitor_signals(limit: int = 10) -> dict:
    import competitor
    return {"signals": competitor.get_actionable_signals(max(1, min(int(limit or 10), 25)))}


@register("schedules",
          "Daily auto-run schedules of every pipeline, when each last fired, and the keyword queue.", "read")
def schedules() -> dict:
    from jsonio import read_json
    base = _base()
    cfg = read_json(base / "schedule.json", default={}) or {}
    import keywords_queue
    return {
        "main": {k: v for k, v in cfg.items() if k not in ("meditation", "tutorial")} or
                {"enabled": False, "time": "09:00", "count": 1},
        "meditation": cfg.get("meditation") or {"enabled": False},
        "main_last_fired": read_json(base / "data" / "scheduler_state.json", default={}),
        "meditation_last_fired": read_json(base / "data" / "meditation_scheduler_state.json", default={}),
        "keyword_queue": keywords_queue.load_queue()[:25],
    }


@register("recent_logs",
          "Tail of the application log (log.txt), optionally only warnings/errors or lines containing text.",
          "read",
          {"lines": {"type": "integer", "description": "How many matching lines (default 60, max 300)"},
           "level": {"type": "string", "enum": ["all", "warning", "error"]},
           "contains": {"type": "string"}})
def recent_logs(lines: int = 60, level: str = "all", contains: str = "") -> dict:
    from security import redact
    path = _base() / "log.txt"
    if not path.exists():
        return {"lines": [], "note": "log.txt not found"}
    n = max(1, min(int(lines or 60), 300))
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 2_000_000))
        text = f.read().decode("utf-8", "replace")
    rows = text.splitlines()
    if level == "error":
        rows = [r for r in rows if "[ERROR]" in r or "[CRITICAL]" in r or "Traceback" in r]
    elif level == "warning":
        rows = [r for r in rows if any(x in r for x in ("[WARNING]", "[ERROR]", "[CRITICAL]"))]
    if contains:
        rows = [r for r in rows if contains.lower() in r.lower()]
    return {"lines": [redact(r)[:400] for r in rows[-n:]]}


@register("channel_analytics",
          "Live YouTube Analytics for one channel (views, watch time, subscribers, top videos, recent days).",
          "read", {"channel": {"type": "string", "description": "main (default), meditation or a channel id"}})
async def channel_analytics(channel: str = "main") -> dict:
    from web import youtube as _wy
    data = await route(_wy.get_youtube_analytics, channel=channel or "main")
    return data


@register("list_pending_actions", "Actions waiting for the owner's approval, and recently decided ones.", "read",
          {"status": {"type": "string", "enum": ["pending", "executed", "denied", "failed", "expired", "all"]}})
def list_pending_actions(status: str = "pending") -> dict:
    from ops import store
    rows = store.list_actions(None if status == "all" else (status or "pending"), 30)
    return {"actions": [{k: a.get(k) for k in ("id", "tool", "params", "reason", "status", "created_at",
                                               "decided_by")} for a in rows]}


@register("recall_notes", "Notes the manager saved earlier about the owner's preferences and decisions.", "read")
def recall_notes() -> dict:
    import state_store
    return {"notes": state_store.load("ops_notes", default=[])[-50:]}


# ══════════════════════════════════════════════════════════════════════════════
# SAFE tools
# ══════════════════════════════════════════════════════════════════════════════

@register("save_note",
          "Remember a durable fact about the owner's preferences or a decision they made (e.g. 'owner wants "
          "meditation uploads at 02:00 Dhaka time'). Not for temporary data.", "safe",
          {"note": {"type": "string"}}, ["note"])
def save_note(note: str) -> dict:
    import state_store
    from ops.store import now
    note = (note or "").strip()[:500]
    if not note:
        return {"error": "empty note"}

    def _add(cur):
        cur = list(cur or [])
        cur.append({"note": note, "at": now()})
        return cur[-200:]
    state_store.update("ops_notes", _add, default=[])
    return {"saved": note}


@register("refresh_analytics",
          "Pull fresh YouTube analytics for a channel, re-check its goals and update the Learning Agent's memory.",
          "safe", {"channel": {"type": "string", "description": "main (default), meditation or a channel id"}})
async def refresh_analytics(channel: str = "main") -> dict:
    from web import youtube as _wy
    return await route(_wy.sync_all, pass_request=True, body={"channel": channel or "main"})


@register("run_competitor_scan", "Scan the tracked competitor channels for overperforming videos now.", "safe")
async def run_competitor_scan() -> dict:
    from web import growth as _wg
    return await route(_wg.trigger_competitor_scan)


@register("add_keywords",
          "Add topics/keywords to the main pipeline's keyword queue (they are used before auto-research).",
          "safe", {"keywords": {"type": "array", "items": {"type": "string"}}}, ["keywords"])
def add_keywords(keywords: list[str]) -> dict:
    import keywords_queue
    clean = [str(k).strip()[:120] for k in (keywords or []) if str(k).strip()][:20]
    if not clean:
        return {"error": "no keywords"}
    try:
        from content_policy import check_topic
        blocked = [k for k in clean if not check_topic(k).ok]
    except Exception:
        blocked = []
    clean = [k for k in clean if k not in blocked]
    added = keywords_queue.add_keywords(clean, added_by="ops_manager") if clean else 0
    return {"added": added, "blocked_by_content_policy": blocked}


# ══════════════════════════════════════════════════════════════════════════════
# APPROVAL tools
# ══════════════════════════════════════════════════════════════════════════════

def _pipeline_summary(p: dict) -> str:
    name = p.get("pipeline", "main")
    bits = [f"Start the {name} pipeline"]
    if p.get("count"):
        bits.append(f"{p['count']} video(s)")
    if p.get("theme"):
        bits.append(f"theme {p['theme']}")
    if p.get("minutes"):
        bits.append(f"{p['minutes']} min")
    if p.get("topic"):
        bits.append(f"topic “{p['topic']}”")
    if p.get("dry_run"):
        bits.append("dry run (no upload)")
    return ", ".join(bits)


@register("start_pipeline",
          "Start making videos: pipeline main (tech/AI, count 1-5), meditation (count 1-3, optional theme and "
          "minutes) or tutorial (optional topic, language en|bn, minutes). dry_run skips the YouTube upload.",
          "approval",
          {"pipeline": {"type": "string", "enum": ["main", "meditation", "tutorial"]},
           "count": {"type": "integer"},
           "dry_run": {"type": "boolean"},
           "theme": {"type": "string"},
           "minutes": {"type": "number"},
           "topic": {"type": "string"},
           "language": {"type": "string", "enum": ["en", "bn"]}},
          ["pipeline"], summarize=_pipeline_summary)
async def start_pipeline(pipeline: str, count: int = 1, dry_run: bool = False, theme: str = "",
                         minutes: float = 0, topic: str = "", language: str = "") -> dict:
    if pipeline == "main":
        from web import pipeline as _wp
        return await route(_wp.start_run, count=int(count or 1), dry_run=bool(dry_run))
    if pipeline == "meditation":
        from web import meditation as _wm
        body: dict = {"count": int(count or 1), "dry_run": bool(dry_run)}
        if theme:
            body["theme"] = theme
        if minutes:
            body["minutes"] = minutes
        return await route(_wm.meditation_run, pass_request=True, body=body)
    if pipeline == "tutorial":
        from web import tutorial as _wt
        body = {"dry_run": bool(dry_run)}
        if topic:
            body["topic"] = topic
        if language:
            body["language"] = language
        if minutes:
            body["minutes"] = minutes
        return await route(_wt.tutorial_run, pass_request=True, body=body)
    return {"ok": False, "error": f"unknown pipeline {pipeline}"}


@register("stop_pipeline", "Ask a running pipeline to stop after its current video/segment.", "approval",
          {"pipeline": {"type": "string", "enum": ["main", "meditation", "tutorial"]}}, ["pipeline"],
          summarize=lambda p: f"Stop the {p.get('pipeline')} pipeline after the current video")
async def stop_pipeline(pipeline: str) -> dict:
    if pipeline == "main":
        from web import pipeline as _wp
        return await route(_wp.pipeline_stop)
    if pipeline == "meditation":
        from web import meditation as _wm
        return await route(_wm.meditation_stop)
    if pipeline == "tutorial":
        from web import tutorial as _wt
        return await route(_wt.tutorial_stop)
    return {"ok": False, "error": f"unknown pipeline {pipeline}"}


def _video_title(slug: str) -> str:
    try:
        from ops import inventory
        it = inventory.find(slug)
        return f"“{it['title']}” ({slug})" if it else slug
    except Exception:
        return slug


@register("approve_video",
          "Approve a held/waiting video and upload it to YouTube (main, meditation or tutorial).", "approval",
          {"slug": {"type": "string"}, "reason": {"type": "string"}}, ["slug"],
          summarize=lambda p: f"Approve and upload {_video_title(p.get('slug', ''))}")
async def approve_video(slug: str, reason: str = "") -> dict:
    from ops import inventory
    it = inventory.find(slug)
    if not it:
        return {"ok": False, "error": f"no video {slug!r}"}
    if it["pipeline"] == "tutorial":
        from web import tutorial as _wt
        return await route(_wt.tutorial_approve, slug)
    from web import review as _wr
    if it["pipeline"] == "main" and it["status"] == "ready":
        from web import videos as _wv
        return await route(_wv.manual_upload, slug, approved=True)
    return await route(_wr.review_approve, slug)


@register("reject_video", "Reject a held/waiting video so it stays unpublished.", "approval",
          {"slug": {"type": "string"}, "reason": {"type": "string"}}, ["slug"],
          summarize=lambda p: f"Reject {_video_title(p.get('slug', ''))}"
                              + (f" — {p['reason']}" if p.get("reason") else ""))
async def reject_video(slug: str, reason: str = "") -> dict:
    from ops import inventory
    it = inventory.find(slug)
    if not it:
        return {"ok": False, "error": f"no video {slug!r}"}
    if it["pipeline"] == "tutorial":
        from web import tutorial as _wt
        return await route(_wt.tutorial_reject, slug)
    from web import review as _wr
    return await route(_wr.review_reject, slug)


@register("regenerate_thumbnail", "Regenerate the thumbnail of a main-pipeline or meditation video.", "approval",
          {"slug": {"type": "string"}}, ["slug"],
          summarize=lambda p: f"Regenerate the thumbnail of {_video_title(p.get('slug', ''))}")
async def regenerate_thumbnail(slug: str) -> dict:
    from ops import inventory
    it = inventory.find(slug)
    if not it:
        return {"ok": False, "error": f"no video {slug!r}"}
    if it["pipeline"] == "meditation":
        from web import meditation as _wm
        return decode(await _wm.meditation_regenerate_thumbnail(slug, _Body({})))
    if it["pipeline"] == "main":
        from web import videos as _wv
        return await route(_wv.regen_thumbnail, slug)
    return {"ok": False, "error": "thumbnail regeneration is not available for tutorial videos"}


def _schedule_summary(p: dict) -> str:
    parts = [f"Set the {p.get('pipeline')} daily schedule:"]
    if p.get("enabled") is not None:
        parts.append("on" if p.get("enabled") else "off")
    if p.get("time"):
        parts.append(f"at {p['time']}")
    if p.get("count"):
        parts.append(f"{p['count']} video(s)/day")
    if p.get("minutes"):
        parts.append(f"{p['minutes']} min each")
    return " ".join(parts)


@register("update_schedule",
          "Change a pipeline's daily auto-run (main or meditation): enabled, time HH:MM (local time of the PC), "
          "count per day, and minutes (meditation).", "approval",
          {"pipeline": {"type": "string", "enum": ["main", "meditation"]},
           "enabled": {"type": "boolean"}, "time": {"type": "string"},
           "count": {"type": "integer"}, "minutes": {"type": "number"}},
          ["pipeline"], summarize=_schedule_summary)
def update_schedule(pipeline: str, enabled: Optional[bool] = None, time: str = "", count: int = 0,
                    minutes: float = 0) -> dict:
    from jsonio import atomic_write_json, read_json
    from ops.settings import _valid_hhmm
    if time and not _valid_hhmm(time):
        return {"ok": False, "error": "time must be HH:MM"}
    sf = _base() / "schedule.json"
    cfg = read_json(sf, default={}) or {}
    if pipeline == "meditation":
        from meditation import schedule as med_schedule
        cur = med_schedule.normalize(cfg.get("meditation") or {"enabled": False, "time": "02:30"})
        if enabled is not None:
            cur["enabled"] = bool(enabled)
        if not cur["slots"]:
            cur["slots"] = [{"time": "02:30", "days": med_schedule.ALL_DAYS, "minutes": None, "theme": "auto",
                             "custom_theme": ""}]
        if time:                                     # the first daily run moves to this time
            cur["slots"][0]["time"] = time
        if minutes:
            cur["slots"][0]["minutes"] = float(minutes)
        if count:                                    # N runs a day, spaced 4 hours apart
            first = cur["slots"][0]
            hh, mm = (int(x) for x in first["time"].split(":"))
            cur["slots"] = [dict(first, time=f"{(hh + 4 * i) % 24:02d}:{mm:02d}")
                            for i in range(max(1, min(int(count), med_schedule.MAX_SLOTS)))]
        try:
            cur = med_schedule.normalize(cur)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        cfg["meditation"] = cur
        new = cur
    else:
        cfg.setdefault("time", "09:00")
        cfg.setdefault("count", 1)
        cfg.setdefault("enabled", False)
        if enabled is not None:
            cfg["enabled"] = bool(enabled)
        if time:
            cfg["time"] = time
        if count:
            cfg["count"] = max(1, min(int(count), 5))
        new = {k: cfg[k] for k in ("enabled", "time", "count")}
    atomic_write_json(sf, cfg)
    return {"ok": True, "pipeline": pipeline, "schedule": new}
