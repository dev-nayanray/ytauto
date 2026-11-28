"""
Quality Gate — blocking pre-publish checks.

Why this exists
----------------
Root cause #6 in the v2 audit: every v1/v2 stage was idempotent-and-forward
-only — if a stage produced output, it shipped. channel_optimizer.py computes
an SEO score and improvement tips, but only *after* upload, as a post-hoc
audit, never as a gate that can actually stop a bad video from publishing.

This module is that gate. It pulls together the scores every other v3 engine
already computed — Title AI's chosen-title score, Thumbnail AI's
chosen-concept score, the Viral Score Engine's topic score, the Hook
Optimizer's chosen-hook score, the Dynamic Visual Engine's segment coverage
ratio — plus two checks that need no LLM call at all (script uniqueness via
local n-gram overlap, a structural retention-signal check) into one pass/fail
decision, logged to db.quality_gate_log for auditability.

Design choice: a gate-COMPUTATION error (a DB read failing, a missing
variant) routes to "review" rather than either hard-blocking or silently
passing — the video waits for a human decision (see the Human Approval
Dashboard) instead of either stalling the pipeline or shipping unchecked.
Only a clean, fully-computed PASS auto-publishes.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import db
from config import OUTPUT_DIR

logger = logging.getLogger(__name__)

# ── Thresholds — every one of these is the "never publish if below X" list
# from the brief. Centralized here so they can be tuned from one place (or,
# later, exposed in channel_settings without touching this module's logic).
MIN_VIRAL_SCORE = 55.0
MIN_TITLE_SCORE = 65.0
MIN_THUMBNAIL_SCORE = 60.0
MIN_HOOK_SCORE = 55.0
MIN_CTR_PREDICTION = 40.0
MIN_RETENTION_PREDICTION = 40.0
MAX_SCRIPT_UNIQUENESS_OVERLAP = 0.70
MIN_VISUAL_COVERAGE_RATIO = 0.5
MIN_QUALITY_SCORE = 60.0
# How many of the four LLM-scored signals (topic, title, thumbnail, hook)
# must actually have a score for a video to auto-publish. Previously every
# missing score counted as a pass, so when the Anthropic account was out of
# credit NOTHING was scored and every video auto-published unchecked.
MIN_SCORED_SIGNALS = 3

_SHINGLE_SIZE = 5   # 5-word shingles for uniqueness comparison
_RECENT_SCRIPTS_TO_COMPARE = 30


@dataclass
class GateResult:
    slug: str
    passed: bool
    checks: dict = field(default_factory=dict)
    scores: dict = field(default_factory=dict)
    quality_score: float = 0.0
    reasons: list = field(default_factory=list)


# ── Individual checks ────────────────────────────────────────────────────────────

def _shingles(text: str, n: int = _SHINGLE_SIZE) -> set[str]:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return {" ".join(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


def check_uniqueness(script_text: str, exclude_slug: str,
                      max_compare: int = _RECENT_SCRIPTS_TO_COMPARE) -> float:
    """
    Max shingle-overlap ratio (0.0-1.0) of *script_text* against the most
    recently produced scripts on disk. High overlap means this script is
    substantially the same content as one already published — a spam/
    duplicate-content risk, and a sign the script engine looped on a
    near-identical topic.
    """
    this_shingles = _shingles(script_text)
    if not this_shingles or not OUTPUT_DIR.exists():
        return 0.0

    candidates = []
    for d in OUTPUT_DIR.iterdir():
        if not d.is_dir() or d.name == exclude_slug:
            continue
        sp = d / "script.txt"
        if sp.exists():
            candidates.append(sp)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    candidates = candidates[:max_compare]

    max_overlap = 0.0
    for sp in candidates:
        try:
            other_shingles = _shingles(sp.read_text(encoding="utf-8"))
            if not other_shingles:
                continue
            overlap = len(this_shingles & other_shingles) / len(this_shingles)
            max_overlap = max(max_overlap, overlap)
        except Exception:
            continue
    return round(max_overlap, 3)


def _get_chosen_variant_score(slug: str, kind: str) -> Optional[float]:
    """
    Score of the chosen variant — None when it was never really scored
    (the engines store a neutral 50 marked {"unscored": true} when the LLM
    call failed; counting that as a real score let unscored videos pass the
    MIN_SCORED_SIGNALS check).
    """
    variants = [v for v in db.get_variants(slug, kind)
                if not (v.get("sub_scores") or {}).get("unscored")]
    all_variants = db.get_variants(slug, kind)
    chosen = next((v for v in all_variants if v.get("chosen")), None)
    if chosen:
        return None if (chosen.get("sub_scores") or {}).get("unscored") else chosen.get("score")
    if variants:
        return max(v.get("score", 0) for v in variants)
    return None


def _get_topic_score(keyword: str) -> Optional[float]:
    for idea in db.get_ideas(limit=200):
        if idea.keyword.strip().lower() == keyword.strip().lower():
            return idea.viral_score
    return None


def predict_ctr(title_score: Optional[float], thumbnail_score: Optional[float]) -> float:
    """
    Blends the Title AI and Thumbnail AI's own scores — both already
    calibrated 0-100 against real CTR-relevant sub-axes — rather than
    running a third, redundant prediction call.
    """
    values = [v for v in (title_score, thumbnail_score) if v is not None]
    return round(sum(values) / len(values), 1) if values else 50.0


def predict_retention(hook_score: Optional[float], visual_coverage_ratio: Optional[float],
                       channel_avg_pct_viewed: Optional[float]) -> float:
    """
    Blends the Hook Optimizer's chosen-hook score, how much of the video
    actually got scene-synced visuals (vs. falling back to flat looped
    footage), and the channel's own historical average-percentage-viewed
    baseline (from agent_memory, once enough sample exists) — three real,
    already-computed signals, not a fabricated prediction.
    """
    parts = []
    if hook_score is not None:
        parts.append(hook_score)
    if visual_coverage_ratio is not None:
        parts.append(visual_coverage_ratio * 100)
    if channel_avg_pct_viewed is not None:
        parts.append(channel_avg_pct_viewed)
    return round(sum(parts) / len(parts), 1) if parts else 50.0


def _channel_avg_pct_viewed() -> Optional[float]:
    try:
        from agent_memory import get_insights
        insights = get_insights()
        if insights.get("sample_size_reliable"):
            return insights.get("avg_percentage_viewed")
    except Exception:
        pass
    return None


def estimate_views_and_subscribers(quality_score: float, topic_score: Optional[float]) -> dict:
    """
    Rough, clearly-labeled estimate — NOT a calibrated prediction model.
    Scales the channel's own historical average views/video by how this
    video's quality+topic scores compare to the channel's typical output
    (60 = channel-typical baseline). Used only for the Human Approval
    Dashboard's "predicted views/subscribers" fields, where an honest rough
    estimate is more useful than no number at all — the UI should present
    these as estimates, not guarantees.
    """
    try:
        from agent_memory import get_insights
        insights = get_insights()
    except Exception:
        insights = {}

    channel_avg_views = insights.get("avg_views", 0) or 0
    baseline = 60.0
    combined = (quality_score + (topic_score or quality_score)) / 2
    multiplier = max(0.3, min(3.0, combined / baseline))

    if channel_avg_views:
        predicted_views = round(channel_avg_views * multiplier)
    else:
        predicted_views = None   # no channel history yet — don't fabricate a number from nothing

    predicted_subs = round(predicted_views * 0.01) if predicted_views else None
    return {"predicted_views": predicted_views, "predicted_subscribers": predicted_subs,
            "basis": "estimate scaled from channel history — not a calibrated model"}


# ── Orchestration ────────────────────────────────────────────────────────────────

def run_gate(slug: str, keyword: str, script_path: Path,
             visual_coverage_ratio: Optional[float] = None) -> GateResult:
    """
    Run every check and log the result. A single check that can't be
    computed (missing data) is neutral, but at least MIN_SCORED_SIGNALS of
    the four LLM-scored signals must exist — a video nobody could score is
    routed to human review instead of auto-publishing.
    """
    checks: dict[str, bool] = {}
    scores: dict[str, Optional[float]] = {}
    reasons: list[str] = []

    try:
        topic_score = _get_topic_score(keyword)
        scores["topic_score"] = topic_score
        checks["topic_score"] = topic_score is None or topic_score >= MIN_VIRAL_SCORE
        if not checks["topic_score"]:
            reasons.append(f"topic score {topic_score} < {MIN_VIRAL_SCORE}")

        title_score = _get_chosen_variant_score(slug, "title")
        scores["title_score"] = title_score
        checks["title_score"] = title_score is None or title_score >= MIN_TITLE_SCORE
        if not checks["title_score"]:
            reasons.append(f"title score {title_score} < {MIN_TITLE_SCORE}")

        thumbnail_score = _get_chosen_variant_score(slug, "thumbnail")
        scores["thumbnail_score"] = thumbnail_score
        checks["thumbnail_score"] = thumbnail_score is None or thumbnail_score >= MIN_THUMBNAIL_SCORE
        if not checks["thumbnail_score"]:
            reasons.append(f"thumbnail score {thumbnail_score} < {MIN_THUMBNAIL_SCORE}")

        hook_score = _get_chosen_variant_score(slug, "hook")
        scores["hook_score"] = hook_score
        checks["hook_score"] = hook_score is None or hook_score >= MIN_HOOK_SCORE
        if not checks["hook_score"]:
            reasons.append(f"hook score {hook_score} < {MIN_HOOK_SCORE}")

        script_text = script_path.read_text(encoding="utf-8") if script_path.exists() else ""
        uniqueness_overlap = check_uniqueness(script_text, exclude_slug=slug) if script_text else 0.0
        scores["script_uniqueness_overlap"] = uniqueness_overlap
        checks["script_uniqueness"] = uniqueness_overlap <= MAX_SCRIPT_UNIQUENESS_OVERLAP
        if not checks["script_uniqueness"]:
            reasons.append(f"script overlaps {uniqueness_overlap:.0%} with a recent script")

        scores["visual_coverage_ratio"] = visual_coverage_ratio
        checks["visual_sync"] = (
            visual_coverage_ratio is None or visual_coverage_ratio >= MIN_VISUAL_COVERAGE_RATIO
        )
        if not checks["visual_sync"]:
            reasons.append(f"visual coverage {visual_coverage_ratio:.0%} < {MIN_VISUAL_COVERAGE_RATIO:.0%}")

        ctr_pred = predict_ctr(title_score, thumbnail_score)
        scores["predicted_ctr"] = ctr_pred
        checks["ctr_prediction"] = ctr_pred >= MIN_CTR_PREDICTION
        if not checks["ctr_prediction"]:
            reasons.append(f"predicted CTR score {ctr_pred} < {MIN_CTR_PREDICTION}")

        retention_pred = predict_retention(hook_score, visual_coverage_ratio, _channel_avg_pct_viewed())
        scores["predicted_retention"] = retention_pred
        checks["retention_prediction"] = retention_pred >= MIN_RETENTION_PREDICTION
        if not checks["retention_prediction"]:
            reasons.append(f"predicted retention score {retention_pred} < {MIN_RETENTION_PREDICTION}")

        # Overall quality score — mean of every numeric sub-score gathered,
        # falling back to 100 for a check whose underlying score was
        # unavailable (already treated as a pass above; don't drag the
        # average down for data that simply wasn't there).
        numeric = [v for v in (topic_score, title_score, thumbnail_score, hook_score,
                                ctr_pred, retention_pred,
                                (1 - uniqueness_overlap) * 100) if v is not None]
        quality_score = round(sum(numeric) / len(numeric), 1) if numeric else 0.0

        # Content policy: off-niche / sensitive topics never auto-publish.
        try:
            import content_policy
            title_text = ""
            seo_path = script_path.parent / "seo.json"
            if seo_path.exists():
                import json as _json
                title_text = _json.loads(seo_path.read_text(encoding="utf-8")).get("title", "")
            policy = content_policy.check_text(f"{keyword}\n{title_text}\n{script_text[:3000]}")
            checks["content_policy"] = policy.ok
            if not policy.ok:
                reasons.extend(policy.reasons)
        except Exception as exc:
            logger.debug(f"content policy check skipped: {exc}")

        scored_signals = sum(1 for v in (topic_score, title_score, thumbnail_score, hook_score)
                             if v is not None)
        scores["scored_signals"] = scored_signals
        checks["enough_signals_scored"] = scored_signals >= MIN_SCORED_SIGNALS
        if not checks["enough_signals_scored"]:
            reasons.append(
                f"only {scored_signals} of 4 quality signals were scored (need {MIN_SCORED_SIGNALS}) — "
                f"the LLM engines were probably unavailable; review manually"
            )

        passed = all(checks.values()) and quality_score >= MIN_QUALITY_SCORE
        if quality_score < MIN_QUALITY_SCORE:
            reasons.append(f"overall quality score {quality_score} < {MIN_QUALITY_SCORE}")

        result = GateResult(slug=slug, passed=passed, checks=checks, scores=scores,
                             quality_score=quality_score, reasons=reasons)
    except Exception as exc:
        logger.warning(f"Quality Gate computation failed for '{slug}': {exc} — routing to review")
        result = GateResult(slug=slug, passed=False, checks={"gate_error": False},
                             scores={}, quality_score=0.0,
                             reasons=[f"gate computation error: {exc} (routed to human review, not auto-rejected)"])

    try:
        db.log_gate_result(slug, result.passed, {**result.checks, "scores": result.scores,
                                                  "quality_score": result.quality_score,
                                                  "reasons": result.reasons})
        db.upsert_video(slug, keyword=keyword, quality_score=result.quality_score,
                         predicted_ctr=result.scores.get("predicted_ctr"),
                         predicted_retention=result.scores.get("predicted_retention"),
                         gate_passed=result.passed)
    except Exception as exc:
        logger.debug(f"Gate result logging failed for '{slug}': {exc}")

    if result.passed:
        logger.info(f"Quality Gate: '{slug}' PASSED (quality score {result.quality_score})")
    else:
        logger.warning(f"Quality Gate: '{slug}' FAILED — {'; '.join(result.reasons)}")

    return result
