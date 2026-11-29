"""
Title AI — generate many, score every one, ship only the best.

Why this exists
----------------
seo.py's v1/v2 title generation was one-shot: a single Claude call produced
one title and it shipped as-is. There was no mechanism to generate
alternatives, no scoring, and nothing to compare a title against what has
actually worked on this channel or what competitors are currently running.
That's root cause #5 in the v2 audit ("one-shot generation everywhere;
nothing is chosen among alternatives").

This module generates 100 candidate titles across 10 proven formula
categories (10 each), scores every one on five independent axes, and
returns the top 3 — with every candidate persisted to the `variants` table
(db.py) so rejected titles stay auditable and the Learning Agent can later
correlate category/pattern with real performance via
db.get_historical_variant_performance().
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

import anthropic

import db
from config import ANTHROPIC_API_KEY, CHANNEL_NICHE, CLAUDE_MODEL

logger = logging.getLogger(__name__)

# The 10 title categories requested — each gets its own short, cheap
# generation call so category tagging is exact (not inferred after the fact).
CATEGORIES: dict[str, str] = {
    "curiosity":    "A curiosity-gap title that withholds the key detail — the viewer MUST click to find out.",
    "how_to":       "A how-to / instructional title with a clear, specific outcome and timeframe.",
    "mistake":      "A title centered on a common mistake the viewer is probably making.",
    "warning":      "A warning-style title (stop/never/danger/avoid) about a real risk in this topic.",
    "comparison":   "A head-to-head comparison title (X vs Y, or 'which is better') for this topic space.",
    "story":        "A first-person story/experience title ('I tried/tested/built...').",
    "list":         "A numbered list title ('7 ways to...', '5 tools that...').",
    "prediction":   "A forward-looking prediction title about where this topic is heading.",
    "case_study":   "A case-study / results title with a concrete, specific outcome or number.",
    "controversial":"A contrarian/controversial title that challenges a common belief about this topic.",
}

_HAIKU_MODEL = "claude-haiku-4-5-20251001"
_SCORE_BATCH_SIZE = 20
N_PER_CATEGORY_DEFAULT = 10
TOP_N_DEFAULT = 3


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)


def _anthropic_known_exhausted() -> bool:
    """
    True if Anthropic is known to be failing account-wide (credit/billing)
    right now — checked once at the top of run_title_engine() so a dry
    account fails straight to the fallback instead of attempting up to 15
    doomed API calls (10 generation + up to 5 scoring batches) per video.
    """
    try:
        from cost_tracker import is_anthropic_known_exhausted
        return is_anthropic_known_exhausted()
    except Exception:
        return False


def _log_cost(stage: str, model: str, usage, slug: str = "", keyword: str = "") -> None:
    try:
        from cost_tracker import log_usage, record_anthropic_success
        log_usage(stage, model, usage.input_tokens, usage.output_tokens, slug=slug, keyword=keyword)
        record_anthropic_success()
    except Exception:
        pass


def _extract_json_array(text: str) -> list:
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        return []
    try:
        return json.loads(m.group())
    except Exception:
        return []


def _extract_json_object(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(m.group())
    except Exception:
        return {}


# ── Generation ───────────────────────────────────────────────────────────────────

def generate_titles_for_category(
    keyword: str, script_summary: str, category: str, instruction: str,
    competitor_titles: Optional[list[str]] = None, n: int = N_PER_CATEGORY_DEFAULT,
    slug: str = "",
) -> list[str]:
    """Generate n titles for one formula category. Cheap haiku call."""
    if not ANTHROPIC_API_KEY:
        return []
    competitor_block = ""
    if competitor_titles:
        competitor_block = (
            "\nCompetitor titles currently ranking for this topic (for contrast, "
            "do not copy):\n" + "\n".join(f"- {t}" for t in competitor_titles[:5])
        )

    # Prompt evolution: inject this channel's own accumulated performance
    # data (self_optimize.py) so the generator is biased toward patterns
    # that have actually worked here, without a human hand-editing the
    # prompt text. Empty string (no-op) until there's enough sample size.
    try:
        import self_optimize as _so
        evolution_block = _so.get_prompt_evolution_context("title")
    except Exception:
        evolution_block = ""

    prompt = f"""You are generating YouTube titles for: "{keyword}"
Channel niche: {CHANNEL_NICHE}
Script summary: {script_summary or "(not available — infer from the keyword)"}
{competitor_block}
{evolution_block}
Generate exactly {n} titles using ONLY this formula:
{instruction}

Constraints:
  - 40-70 characters ideal, never over 100
  - Contains the real topic/keyword naturally (not keyword-stuffed)
  - Max 2 CAPS words for emphasis
  - Must be literally true given the script summary — no overpromising

Return ONLY JSON, no markdown: {{"titles": ["...", ...]}}"""
    try:
        import prompt_registry as _pr
        _pr.track("title_gen", prompt)
    except Exception:
        pass
    try:
        client = _client()
        message = client.messages.create(
            model=_HAIKU_MODEL, max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("title_gen", _HAIKU_MODEL, message.usage, slug=slug, keyword=keyword)
        parsed = _extract_json_object(message.content[0].text.strip())
        titles = parsed.get("titles", [])
        return [t.strip() for t in titles if isinstance(t, str) and 10 < len(t) < 100][:n]
    except Exception as exc:
        logger.warning(f"Title generation failed for category '{category}': {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return []


def generate_all_titles(
    keyword: str, script_summary: str,
    competitor_titles: Optional[list[str]] = None,
    n_per_category: int = N_PER_CATEGORY_DEFAULT,
    slug: str = "",
) -> list[dict]:
    """Generate across all 10 categories. Returns [{content, category}, ...]."""
    out: list[dict] = []
    seen: set[str] = set()
    for category, instruction in CATEGORIES.items():
        titles = generate_titles_for_category(
            keyword, script_summary, category, instruction,
            competitor_titles=competitor_titles, n=n_per_category, slug=slug,
        )
        for t in titles:
            key = " ".join(t.lower().split())
            if key in seen:
                continue           # same title from two categories: score it once
            seen.add(key)
            out.append({"content": t, "category": category})
    logger.info(f"Title AI: generated {len(out)} candidates across {len(CATEGORIES)} categories")
    return out


# ── Scoring ──────────────────────────────────────────────────────────────────────

_SCORE_AXES = ("search_match", "curiosity_gap", "emotional_charge", "truthfulness", "length_fit")


def _score_batch(batch: list[dict], keyword: str, script_summary: str, slug: str = "") -> dict[int, dict]:
    """
    Score one batch of titles. Returns {index_in_batch: {axis: score, "total": 0-100}}.

    Indexed rather than keyed by the title's own text: matching by position
    is robust regardless of whether the model echoes the title back with
    100% exact fidelity — a real run showed this exact pattern silently
    defaulting every hook to a neutral score in hooks.py when text was long
    enough to invite minor rewording (see hooks.py's score_hooks for the
    full story). Titles are short enough that content-matching usually
    worked, but "usually" isn't a foundation for a scoring rubric.
    """
    if not ANTHROPIC_API_KEY or not batch:
        return {}
    indexed = [{"index": i, "title": t["content"]} for i, t in enumerate(batch)]
    prompt = f"""Score each YouTube title 0-10 on five axes for this video:

Topic: "{keyword}"
Script summary: {script_summary or "(not available)"}

Axes:
  search_match      — does it contain the real topic/keyword naturally?
  curiosity_gap      — does it create a real information gap that demands a click?
  emotional_charge   — does it carry genuine emotional pull (not empty hype)?
  truthfulness       — is it literally supportable by the script summary? (score <= 3 if it overpromises)
  length_fit         — is it 40-70 characters, well-formed, not keyword-stuffed?

Titles (score by index, one entry per index, do not skip any):
{json.dumps(indexed)}

Return ONLY JSON, no markdown:
{{"scores": [{{"index": 0, "search_match": 0-10, "curiosity_gap": 0-10,
"emotional_charge": 0-10, "truthfulness": 0-10, "length_fit": 0-10}}]}}"""
    try:
        client = _client()
        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=1800,
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("title_score", CLAUDE_MODEL, message.usage, slug=slug, keyword=keyword)
        parsed = _extract_json_object(message.content[0].text.strip())
        results: dict[int, dict] = {}
        from llm_json import as_index, as_score
        for row in parsed.get("scores", []):
            if not isinstance(row, dict):
                continue
            idx = as_index(row.get("index"))
            if idx is None or idx >= len(batch):
                continue
            axes = {a: as_score(row.get(a), 0, 10, 5.0) for a in _SCORE_AXES}
            total = round(sum(axes.values()) / (len(_SCORE_AXES) * 10) * 100, 1)
            results[idx] = {**axes, "total": total}
        return results
    except Exception as exc:
        logger.warning(f"Title scoring batch failed: {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return {}


def score_titles(titles: list[dict], keyword: str, script_summary: str, slug: str = "") -> list[dict]:
    """Score every title, chunked to keep prompts manageable. Mutates and returns the list."""
    for i in range(0, len(titles), _SCORE_BATCH_SIZE):
        batch = titles[i:i + _SCORE_BATCH_SIZE]
        scores = _score_batch(batch, keyword, script_summary, slug=slug)
        for j, t in enumerate(batch):
            s = scores.get(j)
            if s:
                t["sub_scores"] = {k: v for k, v in s.items() if k != "total"}
                t["score"] = s["total"]
            else:
                # Neutral default for ranking, but marked so the Quality Gate
                # doesn't count it as a real score.
                t["sub_scores"] = {"unscored": True}
                t["score"] = 50.0
    return titles


# ── Orchestration ────────────────────────────────────────────────────────────────

def run_title_engine(
    keyword: str, slug: str, script_summary: str = "",
    competitor_titles: Optional[list[str]] = None,
    n_per_category: int = N_PER_CATEGORY_DEFAULT, top_n: int = TOP_N_DEFAULT,
) -> dict:
    """
    Full pipeline: generate ~100 titles (10 categories x n_per_category),
    score every one, persist all to db.variants, mark the winner chosen.

    Returns {"top": [top_n scored dicts, best first], "all_count": int}.
    Falls back to a single-title heuristic if ANTHROPIC_API_KEY is unset,
    so the caller (seo.py) always gets a usable title.
    """
    if not ANTHROPIC_API_KEY or _anthropic_known_exhausted():
        fallback = keyword[:70]
        return {"top": [{"content": fallback, "category": "fallback", "score": 50.0}],
                "all_count": 1}

    candidates = generate_all_titles(
        keyword, script_summary, competitor_titles=competitor_titles,
        n_per_category=n_per_category, slug=slug,
    )
    if not candidates:
        fallback = keyword[:70]
        return {"top": [{"content": fallback, "category": "fallback", "score": 50.0}],
                "all_count": 0}

    candidates = score_titles(candidates, keyword, script_summary, slug=slug)

    # Bias toward patterns that have actually converted views historically,
    # per category — a small nudge, not an override, so a genuinely strong
    # new title from a historically weak category can still win.
    for t in candidates:
        hist = db.get_historical_variant_performance("title", t["category"])
        if hist:
            t["score"] = round(min(100.0, t["score"] * 1.0 + min(10.0, hist / 1000)), 1)

    candidates.sort(key=lambda t: t["score"], reverse=True)

    variant_ids = db.insert_variants_bulk(slug, "title", candidates)
    for vid, t in zip(variant_ids, candidates):
        t["variant_id"] = vid

    # Automatic A/B testing: most of the time ship the top scorer, but
    # occasionally (see ab_testing.py) ship #2 instead so real outcome data
    # eventually covers more of the scoring space — otherwise the scoring
    # rubric itself can never be checked against reality.
    chosen_idx, is_experiment = 0, False
    try:
        import ab_testing as _ab
        chosen_idx, is_experiment = _ab.select_with_experiment(len(candidates))
    except Exception:
        pass
    if variant_ids:
        db.mark_variant_chosen(variant_ids[chosen_idx])
        if is_experiment:
            logger.info(f"Title AI: A/B experiment — shipping #{chosen_idx + 1} instead of #1")

    # AI Memory: remember every generated title so future videos can recall
    # "titles similar to this one and how they performed" (memory.py).
    try:
        import memory as _mem
        for t in candidates:
            _mem.remember_variant(slug, "title", t["variant_id"], t["content"])
    except Exception:
        pass

    # Reorder so the chosen candidate is always top[0], regardless of
    # whether it was the pure top-scorer or an A/B exploration pick.
    if chosen_idx != 0:
        candidates.insert(0, candidates.pop(chosen_idx))

    top = candidates[:top_n]
    logger.info(
        "Title AI: top %d of %d — %s",
        len(top), len(candidates),
        ", ".join(f"'{t['content']}'({t['score']})" for t in top),
    )
    return {"top": top, "all_count": len(candidates)}
