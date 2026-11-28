"""
Self-Optimization Engine — mines accumulated performance data into
actionable learnings, and feeds them back into generation prompts.

Why this exists
----------------
agent_memory.py already computes channel-level insights (best upload day,
best script length bracket). This goes one level more specific: for every
variant kind (title/hook/thumbnail) and category within it (e.g. title
category "curiosity" vs "how_to"), it computes the average views/CTR of
published videos whose CHOSEN variant came from that category, and writes
a structured, confidence-rated finding to db.learnings whenever there's
enough sample size to trust it — never from a handful of noisy data points.

get_prompt_evolution_context() then turns the most confident recent
learnings into a short text block that titles.py / hooks.py / script.py
inject directly into their generation prompts. That injection is the actual
"prompt evolution" mechanism the growth-platform brief asks for: prompts
change behavior based on accumulated evidence, with no human hand-editing
the prompt text.
"""
from __future__ import annotations

import logging
from collections import defaultdict

import db

logger = logging.getLogger(__name__)

MIN_SAMPLE_FOR_LEARNING = 3   # published videos needed in a category before trusting it


def analyze_variant_performance(kind: str) -> dict[str, dict]:
    """
    For every category within *kind* (title/hook/thumbnail), computes avg
    views/CTR of published videos whose CHOSEN variant of that kind came
    from that category. Returns {category: {avg_views, avg_ctr, n}}.
    """
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT va.category as category, v.views as views, v.ctr as ctr "
            "FROM variants va JOIN videos v ON v.slug = va.slug "
            "WHERE va.kind=? AND va.chosen=1 AND v.views IS NOT NULL",
            (kind,),
        ).fetchall()

    by_category: dict[str, list] = defaultdict(list)
    for r in rows:
        by_category[r["category"]].append(r)

    results = {}
    for category, items in by_category.items():
        views = [i["views"] for i in items if i["views"] is not None]
        ctrs = [i["ctr"] for i in items if i["ctr"] is not None]
        results[category] = {
            "avg_views": round(sum(views) / len(views)) if views else None,
            "avg_ctr": round(sum(ctrs) / len(ctrs), 4) if ctrs else None,
            "n": len(items),
        }
    return results


def refresh_learnings() -> int:
    """
    Recomputes variant-performance analysis for title/hook/thumbnail and
    writes a db.learnings entry per category that has both enough sample
    size and a real (>=30%) deviation from the channel's own average.
    Meant to run periodically (wired into dashboard.py's existing agent
    auto-learn loop). Returns the number of learnings written this call.
    """
    written = 0
    for kind in ("title", "hook", "thumbnail"):
        analysis = analyze_variant_performance(kind)
        if not analysis:
            continue
        # Weighted by video count — the old unweighted mean of category means
        # let a 1-video category count as much as a 20-video one.
        weighted = [(v["avg_views"], v["n"]) for v in analysis.values() if v["avg_views"] is not None]
        total_n = sum(n for _, n in weighted)
        channel_avg = sum(a * n for a, n in weighted) / total_n if total_n else None
        if not channel_avg:
            continue
        recent = {(l["evidence"] or {}).get("category"): l
                  for l in reversed(db.get_learnings(scope=f"{kind}_pattern", limit=200))}

        for category, stats in analysis.items():
            if stats["n"] < MIN_SAMPLE_FOR_LEARNING or not stats["avg_views"]:
                continue
            ratio = stats["avg_views"] / channel_avg
            if ratio >= 1.3:
                finding = (f"{kind} category '{category}' outperforms channel average by "
                           f"{ratio:.1f}x ({stats['avg_views']:,} vs {channel_avg:,.0f} avg views)")
            elif ratio <= 0.7:
                finding = (f"{kind} category '{category}' underperforms channel average "
                           f"({ratio:.1f}x, {stats['avg_views']:,} vs {channel_avg:,.0f} avg views)")
            else:
                continue   # roughly average — not worth recording as a learning
            confidence = "high" if stats["n"] >= 8 else "medium"
            prev = recent.get(category)
            if prev and (prev["evidence"] or {}).get("n") == stats["n"] \
                    and (prev["evidence"] or {}).get("avg_views") == stats["avg_views"]:
                continue   # nothing new since the last cycle — don't write a duplicate
            try:
                db.insert_learning(
                    f"{kind}_pattern", finding, confidence=confidence,
                    evidence={"category": category, **stats, "channel_avg_views": round(channel_avg)},
                )
                written += 1
            except Exception as exc:
                logger.debug(f"Failed to write learning for {kind}/{category}: {exc}")
    if written:
        logger.info(f"Self-Optimization: wrote {written} new learning(s)")
    return written


def get_prompt_evolution_context(kind: str, top_n: int = 3) -> str:
    """
    Short text block summarizing the most confident recent learnings for
    *kind* (title/hook/thumbnail), formatted for direct injection into a
    generation prompt. Empty string if nothing confident enough exists yet —
    a new channel must not get fabricated "historical" guidance from noise.
    """
    learnings = db.get_learnings(scope=f"{kind}_pattern", limit=20)
    confident = [l for l in learnings if l["confidence"] in ("medium", "high")]
    # Newest finding per category only — repeated cycles used to fill all
    # top_n slots with the same finding.
    latest: dict = {}
    for l in confident:   # newest first
        cat = (l.get("evidence") or {}).get("category") or l["finding"]
        latest.setdefault(cat, l)
    confident = list(latest.values())
    if not confident:
        return ""
    confident.sort(key=lambda l: (l["confidence"] == "high", l["created_at"]), reverse=True)
    lines = [f"  - {l['finding']}" for l in confident[:top_n]]
    return (
        "─── LEARNED FROM THIS CHANNEL'S OWN HISTORY (weight this, don't ignore it) ───\n"
        + "\n".join(lines) + "\n"
    )
