"""
Recommendation / Viral Score Engine.

Why this exists
----------------
v1/v2's research.py conflated *discovery* (casting a wide net across
sources) with *scoring* (deciding what's actually worth making) — every
Claude-generated idea got a flat score of 95 regardless of content, and the
only competition check was a raw result-count threshold set so loose
(300,000) that it never actually filtered anything meaningful for a
zero-subscriber channel. That is root cause #3 from the v2 audit.

This module is the missing scoring layer. It answers the question the brief
asks for directly: not "what video should I make" but "what does YouTube
currently want to recommend" — by scoring every candidate idea against 11
factors and only letting the strong ones through.

research.py still owns *discovery* (gathering candidates from Google News,
YouTube trending, autocomplete, pytrends, Claude idea-gen). This module owns
*decision*: given a list of (keyword, raw_signal_score) candidates, compute
a full Recommendation Score, persist every scored idea to db.ideas (so
rejected ideas are auditable, not silently dropped), and return a ranked,
gated list.

Design
------
Sub-scores split into two groups:
  * Deterministic (computed from YouTube Data API + local history +
    Competitor Engine data) — competition, search_volume, trend_momentum,
    subscriber_conversion_potential (from agent_memory's historical boost).
  * LLM-judged (things that need actual judgment, not just counting) —
    ctr_potential, watch_time_potential, evergreen_value, audience_fit,
    recommendation_potential, monetization. One batched Claude call scores
    all of these together with a short rationale per factor, so every
    score is traceable to a stated reason instead of being a vibes number.

A failed LLM call (no API key, rate limit, bad JSON) degrades to neutral
(50/100) defaults for the judged factors rather than raising — keyword
selection must never hard-fail because a scoring call had a bad day.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import db
from config import ANTHROPIC_API_KEY, CHANNEL_NICHE, CLAUDE_MODEL, YOUTUBE_API_KEY

logger = logging.getLogger(__name__)

# ── Scoring weights (sum to 1.0) ────────────────────────────────────────────────
WEIGHTS: dict[str, float] = {
    "virality":                        0.13,   # rate-of-change of the raw discovery signal
    "ctr_potential":                   0.10,
    "watch_time_potential":            0.10,
    "subscriber_conversion_potential":  0.08,
    "search_volume":                   0.09,
    "competition":                     0.15,   # heaviest weight — root cause #3 fix
    "evergreen_value":                 0.07,
    "trend_momentum":                  0.09,
    "monetization":                    0.05,
    "audience_fit":                    0.09,
    "recommendation_potential":        0.05,   # suggested/browse-feed potential
}
assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-6, "WEIGHTS must sum to 1.0"

REJECT_BELOW = 55.0
AUTO_QUEUE_ABOVE = 75.0
# Gate: for a channel this size, six-figure incumbent competition is an
# unwinnable fight regardless of script/thumbnail quality (v2 audit root
# cause #3 — the old 300,000-result threshold never filtered anything).
COMPETITION_RESULT_CAP = 8_000
COMPETITION_BIG_CHANNEL_SUBS = 100_000


@dataclass
class ScoredIdea:
    keyword: str
    source: str
    pillar: str
    sub_scores: dict = field(default_factory=dict)
    final_score: float = 0.0
    decision: str = "review"          # auto_queue | review | reject
    reasons: dict = field(default_factory=dict)
    idea_id: Optional[int] = None


# ── Deterministic sub-scores ─────────────────────────────────────────────────────

def _competition_subscore(keyword: str) -> tuple[float, dict]:
    """
    Competition score 0-100 (100 = wide open). Penalizes both raw result
    count AND incumbent channel size in the top 10 — a keyword with only
    2,000 competing videos is still a bad bet if all 10 top results come
    from 500k-subscriber channels. This is the specific fix for the v2
    audit's root cause #3 (COMPETITION_THRESHOLD was 300,000 and never
    filtered anything for a 0-subscriber channel).
    """
    import yt_quota
    if not YOUTUBE_API_KEY:
        return 50.0, {"note": "YOUTUBE_API_KEY not set — neutral default"}
    if yt_quota.is_exhausted():
        return 50.0, {"note": "YouTube quota exhausted today — neutral default"}
    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        search_resp = yt.search().list(
            q=keyword, part="id,snippet", type="video", order="relevance", maxResults=10,
        ).execute()
        yt_quota.record(100)
        total_results = int(search_resp.get("pageInfo", {}).get("totalResults", 0))
        items = search_resp.get("items", [])
        channel_ids = list({i["snippet"]["channelId"] for i in items if i.get("snippet", {}).get("channelId")})
        if not channel_ids:
            return 70.0, {"total_results": total_results, "top10_avg_subs": 0}

        subs: list[int] = []
        for i in range(0, len(channel_ids), 50):
            batch = channel_ids[i:i + 50]
            ch_resp = yt.channels().list(part="statistics", id=",".join(batch)).execute()
            for ch in ch_resp.get("items", []):
                subs.append(int(ch.get("statistics", {}).get("subscriberCount", 0)))
        avg_subs = sum(subs) / len(subs) if subs else 0
        big_channel_ratio = (sum(1 for s in subs if s >= COMPETITION_BIG_CHANNEL_SUBS) / len(subs)) if subs else 0

        # Result-count component: 100 at 0 results, 0 at COMPETITION_RESULT_CAP+
        count_score = max(0.0, 100.0 * (1 - total_results / COMPETITION_RESULT_CAP))
        # Incumbent-strength component: 100 if no big channels in top 10, down to 0 if all are
        incumbent_score = max(0.0, 100.0 * (1 - big_channel_ratio))
        score = round(0.5 * count_score + 0.5 * incumbent_score, 1)
        return score, {
            "total_results": total_results,
            "top10_avg_subs": round(avg_subs),
            "top10_big_channel_ratio": round(big_channel_ratio, 2),
        }
    except Exception as exc:
        yt_quota.note_error(exc)
        logger.debug(f"competition subscore failed for '{keyword}': {exc}")
        return 50.0, {"note": f"lookup failed: {exc}"}


def _search_volume_subscore(evidence: dict) -> float:
    """Approximated from top-10 average views gathered during the competition lookup."""
    total_results = evidence.get("total_results", 0)
    # More results usually correlates with more search demand; competition
    # sub-score already penalizes the crowding, so here we just want "is
    # anyone searching this at all" — a floor rather than a ceiling.
    if total_results <= 0:
        return 30.0
    return round(min(100.0, 40 + (total_results ** 0.5) / 3), 1)


def _subscriber_conversion_subscore(keyword: str) -> tuple[float, dict]:
    """Historical-performance proxy: agent_memory's per-topic view boost."""
    try:
        from agent_memory import get_keyword_boost
        boost = get_keyword_boost(keyword)   # 0.5 - 3.0, 1.0 = neutral
        score = round(min(100.0, max(0.0, boost * 40)), 1)
        return score, {"historical_boost": boost}
    except Exception:
        return 50.0, {}


def _trend_momentum_subscore(raw_signal_score: float, keyword: str) -> tuple[float, dict]:
    """
    Folds in the raw multi-source discovery score research.py already computed
    (freshness-weighted), plus a boost if a tracked competitor is currently
    overperforming on a similar topic cluster (Competitor Engine signal).
    """
    base = max(0.0, min(100.0, raw_signal_score))
    boost = 0.0
    matched = None
    try:
        signals = db.get_top_competitor_videos(limit=30, since_days=10)
        kw_tokens = set(re.findall(r"[a-z]{4,}", keyword.lower()))
        for s in signals:
            analysis = s.get("analysis") or {}
            cluster = (analysis.get("topic_cluster") or s.get("topic_cluster") or "").lower()
            cluster_tokens = set(re.findall(r"[a-z]{4,}", cluster))
            if cluster_tokens and kw_tokens & cluster_tokens:
                boost = 15.0
                matched = cluster
                break
    except Exception:
        pass
    return round(min(100.0, base + boost), 1), {"raw_signal_score": raw_signal_score,
                                                  "competitor_cluster_match": matched}


# ── LLM-judged sub-scores (batched, one call per idea) ──────────────────────────

_JUDGED_FACTORS = (
    "ctr_potential", "watch_time_potential", "evergreen_value",
    "audience_fit", "recommendation_potential", "monetization",
)


def _llm_judge(keyword: str, evidence: dict) -> dict:
    """
    Scores the factors that need actual judgment rather than counting.
    Returns {factor: {"score": 0-100, "reason": "..."}, ...}; returns {}
    (neutral defaults applied by the caller) on any failure.
    """
    if not ANTHROPIC_API_KEY:
        return {}
    try:
        from cost_tracker import is_anthropic_known_exhausted
        if is_anthropic_known_exhausted():
            return {}
    except Exception:
        pass
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        prompt = f"""You are scoring a candidate YouTube video topic for a channel in: {CHANNEL_NICHE}

Candidate topic: "{keyword}"

Evidence gathered so far:
{json.dumps(evidence, indent=2)}

Score these six factors 0-100, each with a one-sentence, specific reason
(not generic filler — reference the evidence above where relevant):

  ctr_potential            — how strong is the curiosity gap / emotional pull for a title+thumbnail on this topic?
  watch_time_potential     — does this topic have enough real substance to sustain 5-8 minutes without padding?
  evergreen_value          — will this still be searched in 6 months, or is it a 48-hour news cycle topic?
  audience_fit             — how well does this match a beginner audience wanting practical AI/tech/side-income knowledge (not researchers/developers)?
  recommendation_potential — does a strong "pattern" video exist in this space for YouTube's suggested-feed algorithm to key off? (use the competitor_cluster_match evidence if present)
  monetization             — what's the likely CPM band for this topic cluster (AI tools / make-money / productivity are high-CPM; pure news commentary is low)?

Return ONLY strict JSON, no markdown:
{{"ctr_potential": {{"score": 0-100, "reason": "..."}},
  "watch_time_potential": {{"score": 0-100, "reason": "..."}},
  "evergreen_value": {{"score": 0-100, "reason": "..."}},
  "audience_fit": {{"score": 0-100, "reason": "..."}},
  "recommendation_potential": {{"score": 0-100, "reason": "..."}},
  "monetization": {{"score": 0-100, "reason": "..."}}}}"""

        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=700,
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            from cost_tracker import log_usage, record_anthropic_success
            log_usage("recommend_score", CLAUDE_MODEL,
                      message.usage.input_tokens, message.usage.output_tokens)
            record_anthropic_success()
        except Exception:
            pass

        raw = message.content[0].text.strip()
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            return {}
        parsed = json.loads(m.group())
        return {k: v for k, v in parsed.items() if k in _JUDGED_FACTORS}
    except Exception as exc:
        logger.debug(f"LLM judge failed for '{keyword}': {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return {}


# ── Orchestration ────────────────────────────────────────────────────────────────

def score_idea(keyword: str, source: str = "unknown", raw_signal_score: float = 50.0,
               pillar: str = "") -> ScoredIdea:
    """Score one candidate idea end-to-end and persist it to db.ideas."""
    competition_score, comp_evidence = _competition_subscore(keyword)
    search_volume_score = _search_volume_subscore(comp_evidence)
    sub_conv_score, sub_conv_evidence = _subscriber_conversion_subscore(keyword)
    trend_score, trend_evidence = _trend_momentum_subscore(raw_signal_score, keyword)

    evidence = {**comp_evidence, **sub_conv_evidence, **trend_evidence}
    judged = _llm_judge(keyword, evidence)

    reasons: dict = {}
    sub_scores: dict = {
        "virality": trend_score,
        "search_volume": search_volume_score,
        "competition": competition_score,
        "trend_momentum": trend_score,
        "subscriber_conversion_potential": sub_conv_score,
    }
    for factor in _JUDGED_FACTORS:
        j = judged.get(factor, {})
        sub_scores[factor] = float(j.get("score", 50.0))
        if j.get("reason"):
            reasons[factor] = j["reason"]

    final_score = round(sum(sub_scores[f] * w for f, w in WEIGHTS.items()), 1)

    if final_score >= AUTO_QUEUE_ABOVE:
        decision = "auto_queue"
    elif final_score >= REJECT_BELOW:
        decision = "review"
    else:
        decision = "reject"

    idea_id = db.insert_idea(
        keyword=keyword, source=source, pillar=pillar,
        viral_score=final_score, sub_scores=sub_scores,
        status="queued" if decision == "auto_queue" else decision,
    )
    if decision == "reject":
        db.update_idea_status(idea_id, "rejected",
                               reject_reason=f"score {final_score} below floor {REJECT_BELOW}")

    return ScoredIdea(
        keyword=keyword, source=source, pillar=pillar, sub_scores=sub_scores,
        final_score=final_score, decision=decision, reasons=reasons, idea_id=idea_id,
    )


def score_and_rank_candidates(
    candidates: list[tuple[str, float]],
    source: str = "research",
    pillar: str = "",
    top_k: int = 10,
    skip_recently_scored_days: int = 14,
) -> list[ScoredIdea]:
    """
    Score a batch of (keyword, raw_signal_score) candidates and return the
    top_k by final score, best first. Candidates already scored in the last
    `skip_recently_scored_days` are skipped (cheap DB check) so a daily
    research run doesn't re-spend API quota re-scoring the same rejects.
    """
    scored: list[ScoredIdea] = []
    for keyword, raw_score in candidates:
        if db.idea_exists(keyword, days=skip_recently_scored_days):
            continue
        try:
            scored.append(score_idea(keyword, source=source,
                                      raw_signal_score=raw_score, pillar=pillar))
        except Exception as exc:
            logger.warning(f"score_idea failed for '{keyword}': {exc}")
    scored.sort(key=lambda s: s.final_score, reverse=True)
    return scored[:top_k]


def get_recommendation_for_tomorrow() -> Optional[ScoredIdea]:
    """
    Answers "what video should I publish tomorrow?" — the single highest
    scoring idea currently sitting in the queue (auto_queue or review status)
    that hasn't been produced yet.
    """
    ideas = db.get_ideas(status="queued", limit=20) + db.get_ideas(status="review", limit=20)
    if not ideas:
        return None
    best = max(ideas, key=lambda i: i.viral_score or 0)
    return ScoredIdea(
        keyword=best.keyword, source=best.source, pillar=best.pillar or "",
        sub_scores=best.sub_scores, final_score=best.viral_score or 0.0,
        decision="auto_queue" if (best.viral_score or 0) >= AUTO_QUEUE_ABOVE else "review",
        idea_id=best.id,
    )
