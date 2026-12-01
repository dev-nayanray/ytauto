"""
Growth Intelligence Layer (Phase 3).

Why this exists
----------------
Every earlier v3 engine answers a narrow question well (the Viral Score
Engine scores one idea, the Competitor Engine tracks one channel list, the
Learning Agent mines one performance table). This is the layer on top:
the specific questions a growth team actually asks day to day, each
answered from the same structured data every other engine already writes
to db.py — no new data collection, just the queries that were missing.

Each function below maps directly onto one question from the brief. There
is also `ask()`, which takes a free-text question, bundles all of the
structured answers as grounding context, and asks Claude to answer in
natural language — so the system can respond to a question shaped
differently than the seven canonical ones without needing a full NLU
pipeline.
"""
from __future__ import annotations

import json
import logging
from typing import Optional

import db
from config import ANTHROPIC_API_KEY, CLAUDE_MODEL

logger = logging.getLogger(__name__)


def what_should_i_publish_tomorrow() -> Optional[dict]:
    """The single highest-scoring idea currently queued/under review."""
    try:
        import recommend
        idea = recommend.get_recommendation_for_tomorrow()
        if not idea:
            return None
        return {
            "keyword": idea.keyword, "viral_score": idea.final_score,
            "decision": idea.decision, "sub_scores": idea.sub_scores,
        }
    except Exception as exc:
        logger.debug(f"what_should_i_publish_tomorrow failed: {exc}")
        return None


def highest_viral_probability_topic() -> Optional[dict]:
    """Highest-scored idea across the entire backlog, regardless of status."""
    ideas = db.get_ideas(limit=500)
    scored = [i for i in ideas if i.viral_score is not None]
    if not scored:
        return None
    best = max(scored, key=lambda i: i.viral_score)
    return {"keyword": best.keyword, "viral_score": best.viral_score,
            "status": best.status, "sub_scores": best.sub_scores}


def _min_sample() -> int:
    try:
        import self_optimize as so
        return so.MIN_SAMPLE_FOR_LEARNING
    except Exception:
        return 3


def best_historical_title_pattern() -> Optional[dict]:
    """
    Which title category has produced the highest CTR (or views, as a
    fallback) historically. Requires the same minimum sample size per
    category that self_optimize.py uses before writing a real learning —
    without this gate, a category with a single lucky video would get
    reported as "the best pattern," which is noise dressed up as insight.
    """
    try:
        import self_optimize as so
        analysis = so.analyze_variant_performance("title")
        min_n = _min_sample()
        candidates = {k: v for k, v in analysis.items()
                      if v.get("avg_ctr") is not None and v["n"] >= min_n}
        if not candidates:
            candidates = {k: v for k, v in analysis.items()
                          if v.get("avg_views") is not None and v["n"] >= min_n}
            if not candidates:
                return None
            best = max(candidates.items(), key=lambda kv: kv[1]["avg_views"])
            return {"category": best[0], **best[1], "ranked_by": "avg_views (no CTR data yet)"}
        best = max(candidates.items(), key=lambda kv: kv[1]["avg_ctr"])
        return {"category": best[0], **best[1], "ranked_by": "avg_ctr"}
    except Exception as exc:
        logger.debug(f"best_historical_title_pattern failed: {exc}")
        return None


def best_hook_pattern() -> Optional[dict]:
    """Which hook type has produced the best outcomes historically (gated by sample size — see above)."""
    try:
        import self_optimize as so
        analysis = so.analyze_variant_performance("hook")
        min_n = _min_sample()
        candidates = {k: v for k, v in analysis.items()
                      if v.get("avg_views") is not None and v["n"] >= min_n}
        if not candidates:
            return None
        best = max(candidates.items(), key=lambda kv: kv[1]["avg_views"])
        return {"category": best[0], **best[1]}
    except Exception as exc:
        logger.debug(f"best_hook_pattern failed: {exc}")
        return None


def trending_thumbnail_style() -> Optional[dict]:
    """Which thumbnail template style is currently winning selection + performance (gated by sample size)."""
    try:
        import self_optimize as so
        analysis = so.analyze_variant_performance("thumbnail")
        min_n = _min_sample()
        candidates = {k: v for k, v in analysis.items()
                      if v.get("avg_views") is not None and v["n"] >= min_n}
        if not candidates:
            return None
        best = max(candidates.items(), key=lambda kv: kv[1]["avg_views"])
        return {"style": best[0], **best[1]}
    except Exception as exc:
        logger.debug(f"trending_thumbnail_style failed: {exc}")
        return None


def exploding_competitors_today(since_days: int = 1, limit: int = 5) -> list[dict]:
    """Competitor videos with the highest views-per-hour in the last `since_days`."""
    try:
        rows = db.get_top_competitor_videos(limit=limit, since_days=since_days)
        return [{"channel_id": r["channel_id"], "title": r["title"],
                  "views_per_hour": r["views_per_hour"], "views": r["views"],
                  "analysis": r.get("analysis", {})} for r in rows]
    except Exception as exc:
        logger.debug(f"exploding_competitors_today failed: {exc}")
        return []


def low_competition_opportunities(limit: int = 5) -> list[dict]:
    """Queued/review ideas with the strongest competition sub-score (wide open)."""
    ideas = db.get_ideas(limit=300)
    candidates = [i for i in ideas if i.status in ("queued", "review")
                  and i.sub_scores.get("competition") is not None]
    candidates.sort(key=lambda i: i.sub_scores["competition"], reverse=True)
    return [{"keyword": i.keyword, "competition_score": i.sub_scores["competition"],
              "viral_score": i.viral_score} for i in candidates[:limit]]


def audience_requested_content(limit: int = 5) -> list[dict]:
    """Concrete content ideas viewers have actually asked for, mined from real comments."""
    try:
        import audience_insights as ai
        return ai.top_content_ideas(limit=limit)
    except Exception as exc:
        logger.debug(f"audience_requested_content failed: {exc}")
        return []


def _owned_exploding(mine: str, since_days: int = 3, limit: int = 5) -> list[dict]:
    """Breakout competitor videos, only from competitors tracked for channel *mine*."""
    try:
        import competitor
        rows = db.get_top_competitor_videos(limit=200, since_days=since_days)
        rows = [r for r in rows if competitor.owner_of(r["channel_id"]) == mine][:limit]
        return [{"channel_id": r["channel_id"], "title": r["title"], "views_per_hour": r["views_per_hour"],
                 "views": r["views"], "analysis": r.get("analysis", {})} for r in rows]
    except Exception as exc:
        logger.debug(f"owned exploding failed: {exc}")
        return []


def summary(channel: Optional[str] = None) -> dict:
    """
    Every canonical question, answered, for one of my channels (default: the main pipeline's).
    The main channel gets the full pipeline-data answers; other channels get their own best
    uploads (live YouTube data), their identity and the competitors tracked for them.
    """
    import channels
    main_id = channels.resolve("main")
    mine = channels.resolve(channel) if channel else main_id
    if not channel or channel == "main" or mine == main_id:
        data = _main_summary()
        if main_id:
            data["exploding_competitors"] = _owned_exploding(main_id, 1) or data["exploding_competitors"]
        data.update(scope="main", channel_id=main_id, channel_title=channels.channel_title("main"))
        return data
    own_top: list[dict] = []
    try:
        from web.youtube import _channel_uploads
        vids = _channel_uploads(channels.youtube(mine), 50)
        own_top = [{"title": v["title"], "views": v["views"], "likes": v["likes"], "published": v["published"][:10],
                    "is_short": v["is_short"], "seo_score": v["seo"]["score"]}
                   for v in sorted(vids, key=lambda v: -v["views"])[:8]]
    except Exception as exc:
        logger.info(f"own uploads for {mine} unavailable: {exc}")
    return {"scope": "channel", "channel_id": mine, "channel_title": channels.channel_title(mine),
            "roles": channels.roles_of(mine), "identity": channels.profile_brief(mine),
            "own_top_videos": own_top, "exploding_competitors": _owned_exploding(mine, 7, 8),
            "publish_tomorrow": None, "highest_viral_probability_topic": None, "best_title_pattern": None,
            "best_hook_pattern": None, "trending_thumbnail_style": None, "low_competition_opportunities": [],
            "audience_requested_content": []}


def _main_summary() -> dict:
    """The main pipeline's answers (its own idea / title / hook history)."""
    return {
        "publish_tomorrow": what_should_i_publish_tomorrow(),
        "highest_viral_probability_topic": highest_viral_probability_topic(),
        "best_title_pattern": best_historical_title_pattern(),
        "best_hook_pattern": best_hook_pattern(),
        "trending_thumbnail_style": trending_thumbnail_style(),
        "exploding_competitors": exploding_competitors_today(),
        "low_competition_opportunities": low_competition_opportunities(),
        "audience_requested_content": audience_requested_content(),
    }


def ask(question: str, channel: Optional[str] = None) -> str:
    """
    Free-text question answered in natural language, grounded in the same
    structured data summary() returns — so the system can respond to a
    question shaped differently than the seven canonical ones without a
    full NLU pipeline. Falls back to a plain-text dump of summary() if
    ANTHROPIC_API_KEY is unset or the call fails.
    """
    data = summary(channel)
    if not ANTHROPIC_API_KEY:
        return json.dumps(data, indent=2, default=str)
    try:
        from cost_tracker import is_anthropic_known_exhausted
        if is_anthropic_known_exhausted():
            return ("Anthropic API is currently unusable (credit/billing issue) — "
                    "showing raw data instead:\n\n" + json.dumps(data, indent=2, default=str))
    except Exception:
        pass
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        who = data.get("channel_title") or "the channel"
        prompt = f"""You are the growth-intelligence layer for the YouTube channel "{who}".
Answer the question below using ONLY the structured data provided
— if the data doesn't cover the question, say so plainly rather than
guessing. Be concise and specific (cite actual numbers from the data).

Question: {question}

Data:
{json.dumps(data, indent=2, default=str)}"""
        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            from cost_tracker import log_usage, record_anthropic_success
            log_usage("growth_intelligence_ask", CLAUDE_MODEL,
                      message.usage.input_tokens, message.usage.output_tokens)
            record_anthropic_success()
        except Exception:
            pass
        return message.content[0].text.strip()
    except Exception as exc:
        logger.warning(f"growth_intelligence.ask failed, returning raw data: {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return json.dumps(data, indent=2, default=str)
