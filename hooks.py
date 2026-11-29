"""
Hook Optimizer — generate many opening hooks, predict their performance, pick one.

Why this exists
----------------
script.py's system prompt (still true and kept) tells Claude to open with
"a shocking statistic / counterintuitive claim / bold promise" — but it only
ever generates one hook, inline, as the first paragraph of the one-shot
script. There's no comparison, no scoring, and no way to tell whether the
hook that shipped was actually the strongest option. That's the same
one-shot-generation gap as the Title AI, applied to the first 10-15 seconds
of the video — arguably the single highest-leverage sentence in the entire
script, since it decides whether a viewer who already clicked (thanks to the
thumbnail/title) actually stays.

This module generates candidate hooks across the 11 proven hook types,
predicts four performance signals for each, and returns the strongest one
for script.py to build the rest of the script around. Every candidate is
persisted to db.variants (kind="hook") so rejected hooks stay auditable.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Optional

import anthropic

import db
from config import ANTHROPIC_API_KEY, CHANNEL_NICHE, CLAUDE_MODEL

logger = logging.getLogger(__name__)

HOOK_TYPES: dict[str, str] = {
    "curiosity":    "Open a specific information gap the viewer needs closed (withhold the key detail).",
    "shock":        "Lead with a genuinely surprising fact or number about this topic.",
    "question":     "Open with a direct question that the viewer can't help but want answered.",
    "story":        "Open mid-scene, in a specific real moment ('Last week I...') that sets up the topic.",
    "statistic":     "Lead with a striking, specific, real statistic related to this topic.",
    "myth":         "Open by naming a widely-believed myth about this topic that you're about to bust.",
    "mistake":      "Open by naming a specific common mistake almost everyone makes with this topic.",
    "challenge":    "Open with a direct challenge or dare relevant to the topic ('Try this before you...').",
    "comparison":   "Open by contrasting two things in a way that reframes the topic.",
    "prediction":   "Open with a bold, specific claim about where this topic is heading.",
    "urgency":      "Open with a time-sensitive reason this matters right now, not eventually.",
}

_HAIKU_MODEL = "claude-haiku-4-5-20251001"
N_HOOKS_DEFAULT = 25
TOP_N_DEFAULT = 1


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)


def _anthropic_known_exhausted() -> bool:
    """See titles.py's version of this function for the full rationale."""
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


def _extract_json_object(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(m.group())
    except Exception:
        return {}


# ── Generation ───────────────────────────────────────────────────────────────────

def _hooks_per_type(n: int) -> int:
    return max(1, -(-n // len(HOOK_TYPES)))   # ceil division


def generate_hooks_for_type(keyword: str, hook_type: str, instruction: str, n: int,
                             slug: str = "") -> list[str]:
    if not ANTHROPIC_API_KEY:
        return []

    # Prompt evolution: bias generation toward hook types that have actually
    # performed on this channel, per self_optimize.py's accumulated learnings.
    try:
        import self_optimize as _so
        evolution_block = _so.get_prompt_evolution_context("hook")
    except Exception:
        evolution_block = ""

    prompt = f"""Write {n} alternative opening hooks (1-2 sentences each, spoken narration
style, no stage directions) for a YouTube video about: "{keyword}"
Channel niche: {CHANNEL_NICHE}
{evolution_block}
Hook type: {hook_type}
{instruction}

Rules:
  - Spoken narration only — no titles, no "Hook:" labels, no [VISUAL] cues
  - Must NOT start with "Hey", "Hi", "Welcome", or "Today"
  - Every claim must be plausible and specific (real numbers/examples, no
    placeholder stats)
  - 1-2 sentences, punchy — this is the first thing a viewer hears

Return ONLY JSON: {{"hooks": ["...", ...]}}"""
    try:
        import prompt_registry as _pr
        _pr.track("hook_gen", prompt)
    except Exception:
        pass
    try:
        client = _client()
        message = client.messages.create(
            model=_HAIKU_MODEL, max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("hook_gen", _HAIKU_MODEL, message.usage, slug=slug, keyword=keyword)
        parsed = _extract_json_object(message.content[0].text.strip())
        hooks = parsed.get("hooks", [])
        return [h.strip() for h in hooks if isinstance(h, str) and 10 < len(h) < 400][:n]
    except Exception as exc:
        logger.warning(f"Hook generation failed for type '{hook_type}': {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return []


def generate_all_hooks(keyword: str, n: int = N_HOOKS_DEFAULT, slug: str = "") -> list[dict]:
    """Generate across all 11 hook types, trimmed to exactly n total."""
    per_type = _hooks_per_type(n)
    out: list[dict] = []
    for hook_type, instruction in HOOK_TYPES.items():
        hooks = generate_hooks_for_type(keyword, hook_type, instruction, per_type, slug=slug)
        out.extend({"content": h, "category": hook_type} for h in hooks)
    logger.info(f"Hook Optimizer: generated {len(out)} candidates across {len(HOOK_TYPES)} types")
    return out[:n]


# ── Scoring ──────────────────────────────────────────────────────────────────────

_SCORE_METRICS = ("drop_off_probability", "ctr_influence", "curiosity_score", "engagement_score")


def score_hooks(hooks: list[dict], keyword: str, slug: str = "") -> list[dict]:
    """
    Predicts four signals per hook (0-100):
      drop_off_probability — likelihood the viewer clicks away in the first
                              15s BECAUSE of this hook (lower is better)
      ctr_influence        — how much this hook (as seen in previews/shorts
                              clips) would drive additional clicks
      curiosity_score       — strength of the open information gap
      engagement_score      — how likely this hook is to prompt a comment/reaction

    Combined score weights drop-off heaviest (inverted) since a hook that
    makes people leave immediately is worse than a mediocre-but-safe one.
    """
    if not ANTHROPIC_API_KEY or not hooks:
        for h in hooks:
            h["sub_scores"], h["score"] = {}, 50.0
        return hooks

    # Indexed rather than keyed by the hook's own text: a real run showed
    # every hook falling back to the neutral default because the model
    # didn't echo 1-2 full sentences back with 100% exact fidelity (minor
    # rewording/whitespace was enough to break a content-string lookup).
    # Matching by position — the same pattern visual_planner.py already uses
    # successfully — is robust regardless of how faithfully the model quotes
    # the original text back.
    indexed = [{"index": i, "hook": h["content"]} for i, h in enumerate(hooks)]
    prompt = f"""Predict four performance signals (0-100 each) for these candidate
YouTube video opening hooks, for a video about: "{keyword}"

  drop_off_probability — likelihood a viewer clicks away in the first 15
                          seconds because of this hook (100 = very likely to
                          lose them, 0 = very likely to hold them)
  ctr_influence          — how much this hook (visible in previews/shorts
                          clips/thumbngail-adjacent text) would drive extra
                          clicks (100 = strong pull)
  curiosity_score        — how strong is the open information gap it creates
  engagement_score       — how likely viewers are to comment/react to it

Hooks (score by index, one entry per index, do not skip any):
{json.dumps(indexed)}

Return ONLY JSON:
{{"scores": [{{"index": 0, "drop_off_probability": 0-100, "ctr_influence": 0-100,
"curiosity_score": 0-100, "engagement_score": 0-100}}]}}"""
    try:
        client = _client()
        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=1800,
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("hook_score", CLAUDE_MODEL, message.usage, slug=slug, keyword=keyword)
        parsed = _extract_json_object(message.content[0].text.strip())
        from llm_json import as_index
        by_index = {as_index(row.get("index")): row
                    for row in parsed.get("scores", []) if isinstance(row, dict)}
    except Exception as exc:
        logger.warning(f"Hook scoring failed: {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        by_index = {}

    for i, h in enumerate(hooks):
        row = by_index.get(i)
        if not row:
            h["sub_scores"], h["score"] = {"unscored": True}, 50.0
            continue
        from llm_json import as_score
        sub = {m: as_score(row.get(m), 0, 100, 50.0) for m in _SCORE_METRICS}
        combined = round(
            (100 - sub["drop_off_probability"]) * 0.35
            + sub["ctr_influence"] * 0.25
            + sub["curiosity_score"] * 0.25
            + sub["engagement_score"] * 0.15,
            1,
        )
        h["sub_scores"], h["score"] = sub, combined
    return hooks


# ── Orchestration ────────────────────────────────────────────────────────────────

def run_hook_engine(keyword: str, slug: str, n: int = N_HOOKS_DEFAULT,
                     top_n: int = TOP_N_DEFAULT) -> dict:
    """
    Full pipeline: generate ~25 hooks across 11 types, predict performance,
    persist all to db.variants, mark the winner chosen.

    Returns {"top": [top_n scored dicts, best first], "all_count": int}.
    Falls back to an empty top list if ANTHROPIC_API_KEY is unset, so
    script.py can fall back to letting Claude write its own hook inline.
    """
    if not ANTHROPIC_API_KEY or _anthropic_known_exhausted():
        return {"top": [], "all_count": 0}

    candidates = generate_all_hooks(keyword, n=n, slug=slug)
    if not candidates:
        return {"top": [], "all_count": 0}

    candidates = score_hooks(candidates, keyword, slug=slug)

    for h in candidates:
        hist = db.get_historical_variant_performance("hook", h["category"])
        if hist:
            h["score"] = round(min(100.0, h["score"] + min(10.0, hist / 1000)), 1)

    candidates.sort(key=lambda h: h["score"], reverse=True)

    variant_ids = db.insert_variants_bulk(slug, "hook", candidates)
    for vid, h in zip(variant_ids, candidates):
        h["variant_id"] = vid

    # Automatic A/B testing — see ab_testing.py's module docstring for why.
    chosen_idx, is_experiment = 0, False
    try:
        import ab_testing as _ab
        chosen_idx, is_experiment = _ab.select_with_experiment(len(candidates))
    except Exception:
        pass
    if variant_ids:
        db.mark_variant_chosen(variant_ids[chosen_idx])
        if is_experiment:
            logger.info(f"Hook Optimizer: A/B experiment — shipping #{chosen_idx + 1} instead of #1")

    try:
        import memory as _mem
        for h in candidates:
            _mem.remember_variant(slug, "hook", h["variant_id"], h["content"])
    except Exception:
        pass

    if chosen_idx != 0:
        candidates.insert(0, candidates.pop(chosen_idx))

    top = candidates[:top_n]
    logger.info(
        "Hook Optimizer: top %d of %d — %s",
        len(top), len(candidates),
        ", ".join(f"'{h['content'][:50]}...'({h['score']})" for h in top),
    )
    return {"top": top, "all_count": len(candidates)}
