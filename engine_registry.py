"""
AI Engine Registry — health status and activity analysis for every engine
in the pipeline, in one place.

Why this exists
----------------
By this point there are 10+ distinct AI engines (Script Intelligence, Title
AI, Hook Optimizer, Thumbnail AI, Competitor Intelligence, the
Recommendation/Viral Score Engine, Growth Intelligence, the Audience
Insight Engine, plus the non-LLM Learning Agent / Self-Optimization /
Quality Gate / AI Memory) with no single place to see "is this actually
working, when did it last run, what did it do." Every finding in this
session started with manually grepping log.txt or querying cost_log.json by
hand — this aggregates that same real signal into one status per engine
instead.

Two families of engine, two different health definitions:
  * LLM-backed engines — health comes from cost_log.json's per-stage call
    history (recency, volume, cost) blended with the shared Anthropic
    account health flag from cost_tracker.py (a credit/billing outage
    means "blocked", not "idle" — those are different problems).
  * Data-driven engines (Learning Agent, Self-Optimization, Quality Gate,
    AI Memory) never call an LLM themselves (or only incidentally) — their
    health comes from their own data: sample size, last-learn time, gate
    pass rate, embedding count.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

# ── LLM-backed engines: name -> cost_log.json stage names that belong to it ────
_LLM_ENGINES: dict[str, dict] = {
    "script_intelligence": {
        "label": "Script Intelligence",
        "category": "Content Generation",
        "description": "5-stage script pipeline: outline, draft, retention pass, voice pass, fact-check.",
        "stages": ("script_outline", "script", "script_retention_pass", "script_voice_pass", "script_fact_check"),
    },
    "hook_optimizer": {
        "label": "Hook Optimizer",
        "category": "Content Generation",
        "description": "Generates ~25 opening hooks across 11 types, scores and selects the best.",
        "stages": ("hook_gen", "hook_score"),
    },
    "title_ai": {
        "label": "Title AI",
        "category": "Content Generation",
        "description": "Generates 100 titles across 10 formulas, scores on 5 axes, keeps the top 3.",
        "stages": ("title_gen", "title_score"),
    },
    "thumbnail_ai": {
        "label": "Thumbnail AI",
        "category": "Content Generation",
        "description": "Renders 10 thumbnail concepts, scores with pixel analysis + vision judgment.",
        "stages": ("thumbnail_score",),
    },
    "seo_engine": {
        "label": "SEO Engine",
        "category": "Content Generation",
        "description": "Description, tags, hashtags, chapters.",
        "stages": ("seo",),
    },
    "visual_engine": {
        "label": "Dynamic Visual Engine",
        "category": "Content Generation",
        "description": "Per-segment shot planning from the script's own [VISUAL:] cues.",
        "stages": ("visual_plan",),
    },
    "recommendation_engine": {
        "label": "Recommendation / Viral Score Engine",
        "category": "Strategy",
        "description": "11-factor scoring for every candidate topic before it's queued.",
        "stages": ("recommend_score",),
    },
    "competitor_intelligence": {
        "label": "Competitor Intelligence",
        "category": "Strategy",
        "description": "Tracks configured channels, flags real breakout videos with vision analysis.",
        "stages": ("competitor_analysis",),
    },
    "growth_intelligence": {
        "label": "Growth Intelligence",
        "category": "Strategy",
        "description": "Answers standing growth questions + free-text /ask, grounded in real data.",
        "stages": ("growth_intelligence_ask",),
    },
    "audience_insights": {
        "label": "Audience Insight Engine",
        "category": "Strategy",
        "description": "Mines real viewer comments for sentiment and content-idea signals.",
        "stages": ("audience_insights",),
    },
    "tutorial_planner": {
        "label": "Tutorial Planner",
        "category": "Tutorial Studio",
        "description": "Writes each coding tutorial: segments, narration, code, quiz, practice, thumbnail and SEO.",
        "stages": ("tutorial_plan",),
        "pipeline": "main",
    },
    "meditation_director": {
        "label": "Meditation Director",
        "category": "Meditation Studio",
        "description": "Researches trends, picks theme + real footage per scene, music recipe, chapters and SEO.",
        "stages": ("meditation_research", "meditation_script", "meditation_seo"),
        "pipeline": "meditation",
    },
    "channel_seo_ai": {
        "label": "Channel SEO",
        "category": "Channels",
        "description": "Audits and rewrites each channel's description and keywords from its identity.",
        "stages": ("channel_seo_analyze", "channel_seo"),
        "pipeline": "all",
    },
}

# Engines without an explicit pipeline belong to the main (tech/tutorial) pipeline.
_DATA_PIPELINE = "main"

_IDLE_AFTER_DAYS = 3   # no calls in this long -> "idle", not "healthy"


def _hours_since(iso_ts: str) -> float:
    try:
        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    except Exception:
        return 1e9


def _llm_engine_health(stages: tuple[str, ...], account_exhausted: bool) -> dict:
    import cost_tracker as ct
    entries = [e for e in ct.get_all() if e.get("stage") in stages]

    if not entries:
        return {
            "status": "unused", "last_active": None, "calls_24h": 0, "calls_7d": 0,
            "cost_7d": 0.0, "total_calls": 0, "total_cost": 0.0,
            "analysis": "Never called yet — no activity recorded.",
        }

    entries.sort(key=lambda e: e["timestamp"])
    last_ts = entries[-1]["timestamp"]
    hours_since_last = _hours_since(last_ts)

    now = datetime.now(timezone.utc)
    cutoff_24h = (now - timedelta(hours=24)).isoformat()
    cutoff_7d = (now - timedelta(days=7)).isoformat()
    calls_24h = sum(1 for e in entries if e["timestamp"] >= cutoff_24h)
    calls_7d = sum(1 for e in entries if e["timestamp"] >= cutoff_7d)
    cost_7d = round(sum(e["cost_usd"] for e in entries if e["timestamp"] >= cutoff_7d), 4)
    total_cost = round(sum(e["cost_usd"] for e in entries), 4)

    if account_exhausted:
        status = "blocked"
        analysis = "Anthropic account is out of credits/billing — this engine is falling back to defaults until it's resolved."
    elif hours_since_last > _IDLE_AFTER_DAYS * 24:
        status = "idle"
        analysis = f"No activity in {int(hours_since_last / 24)} day(s) — last ran {last_ts[:10]}."
    else:
        status = "active"
        analysis = f"{calls_7d} call(s) in the last 7 days, {calls_24h} in the last 24h. Last active {last_ts[:16].replace('T', ' ')} UTC."

    return {
        "status": status, "last_active": last_ts,
        "calls_24h": calls_24h, "calls_7d": calls_7d, "cost_7d": cost_7d,
        "total_calls": len(entries), "total_cost": total_cost,
        "analysis": analysis,
    }


def _learning_agent_health() -> dict:
    try:
        import agent_memory as am
        ins = am.get_insights()
        n = ins.get("total_videos", 0)
        reliable = ins.get("sample_size_reliable", False)
        if n == 0:
            return {"status": "unused", "analysis": "No video performance data recorded yet."}
        status = "active" if reliable else "warming_up"
        analysis = (
            f"{n} video(s) tracked, avg {ins.get('avg_views', 0)} views. "
            + ("Sample size reliable — insights are trustworthy." if reliable
               else "Sample size still small — insights not yet reliable (needs 8+ videos).")
        )
        return {"status": status, "analysis": analysis, "videos_tracked": n}
    except Exception as exc:
        return {"status": "error", "analysis": f"Could not read agent memory: {exc}"}


def _self_optimization_health() -> dict:
    try:
        import db as _db
        learnings = _db.get_learnings(limit=200)
        if not learnings:
            return {"status": "unused", "analysis": "No learnings written yet — needs 3+ videos per category before it can detect a pattern."}
        recent = [l for l in learnings if _hours_since(l["created_at"]) < 24 * 14]
        return {
            "status": "active",
            "analysis": f"{len(learnings)} learning(s) on record, {len(recent)} in the last 2 weeks.",
            "learnings_count": len(learnings),
        }
    except Exception as exc:
        return {"status": "error", "analysis": f"Could not read learnings: {exc}"}


def _quality_gate_health() -> dict:
    try:
        import db as _db
        history = _db.get_gate_history(limit=50)
        if not history:
            return {"status": "unused", "analysis": "No videos have gone through the gate yet."}
        passed = sum(1 for h in history if h["passed"])
        return {
            "status": "active",
            "analysis": f"{passed}/{len(history)} of the last {len(history)} gated video(s) passed.",
            "pass_rate": round(passed / len(history) * 100, 1),
        }
    except Exception as exc:
        return {"status": "error", "analysis": f"Could not read gate history: {exc}"}


def _ai_memory_health() -> dict:
    try:
        import db as _db
        with _db.get_conn() as conn:
            row = conn.execute("SELECT COUNT(*) as n FROM embeddings").fetchone()
        n = row["n"] if row else 0
        if n == 0:
            return {"status": "unused", "analysis": "No embeddings stored yet."}
        return {"status": "active", "analysis": f"{n} item(s) indexed for semantic search.", "embeddings_count": n}
    except Exception as exc:
        return {"status": "error", "analysis": f"Could not read embeddings: {exc}"}


def get_all_engine_health() -> dict:
    """
    Full health report: every LLM-backed engine (from cost_log.json) plus
    every data-driven engine (from its own tables), plus the shared
    account-level status. This is the single call the dashboard's Engines
    tab and the Telegram /engines command both use.
    """
    try:
        import cost_tracker as ct
        account_exhausted = ct.is_anthropic_known_exhausted()
    except Exception:
        account_exhausted = False

    engines: dict[str, dict] = {}
    for key, meta in _LLM_ENGINES.items():
        health = _llm_engine_health(meta["stages"], account_exhausted)
        engines[key] = {"pipeline": "main", **meta, "kind": "llm", **health}

    data_driven = {
        "learning_agent": {
            "label": "Learning Agent", "category": "Intelligence",
            "description": "Pulls real YouTube Analytics (retention, CTR proxy, traffic sources) per video.",
            "kind": "data", **_learning_agent_health(),
        },
        "self_optimization": {
            "label": "Self-Optimization", "category": "Intelligence",
            "description": "Mines category performance, injects findings into future generation prompts.",
            "kind": "data", **_self_optimization_health(),
        },
        "quality_gate": {
            "label": "Quality Gate", "category": "Intelligence",
            "description": "Blocking pre-publish checks — topic/title/thumbnail/hook score, uniqueness, predicted CTR/retention.",
            "kind": "data", **_quality_gate_health(),
        },
        "ai_memory": {
            "label": "AI Memory", "category": "Intelligence",
            "description": "Local semantic search over every idea/title/hook/thumbnail/script ever produced.",
            "kind": "data", **_ai_memory_health(),
        },
    }
    for v in data_driven.values():
        v.setdefault("pipeline", _DATA_PIPELINE)
    engines.update(data_driven)
    pipelines = {}
    try:
        import channels
        for role, label in (("main", "Main pipeline + Tutorial Studio"), ("meditation", "Meditation Studio")):
            pipelines[role] = {"label": label, "channel": channels.channel_title(role),
                               "channel_id": channels.resolve(role), "connected": channels.is_connected(role)}
        pipelines["all"] = {"label": "All channels", "channel": None, "channel_id": None, "connected": True}
    except Exception:
        pass

    return {
        "account_exhausted": account_exhausted,
        "engines": engines,
        "pipelines": pipelines,
        "summary": {
            "total": len(engines),
            "active": sum(1 for e in engines.values() if e["status"] == "active"),
            "blocked": sum(1 for e in engines.values() if e["status"] == "blocked"),
            "idle": sum(1 for e in engines.values() if e["status"] in ("idle", "unused")),
        },
    }
