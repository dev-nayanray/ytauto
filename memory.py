"""
AI Memory — semantic search over everything the growth platform has ever
produced or observed.

Why this exists
----------------
db.py's tables already store every idea, variant, and competitor video —
but only support exact/structured queries (by slug, by category, by score).
This adds semantic recall: "find topics similar to X", "find titles similar
to this one and how they performed", "has a competitor done something like
this before". Built on embeddings.py (local, no API key) plus db.py's
`embeddings` table (Phase 2 schema addition) — this module owns the mapping
from each memory "type" (topic/competitor/title/hook/thumbnail/script) onto
that shared table, so every other v3 agent gets a small, purpose-named API
instead of writing raw vector-search code itself.

Every remember_*() call is best-effort and never blocks its caller — a
missing embedding is a worse outcome than a slow one, never a crashed
pipeline stage.
"""
from __future__ import annotations

import logging
from typing import Optional

import numpy as np

import db
import embeddings as emb

logger = logging.getLogger(__name__)

# ref_type values used in db.embeddings — title/hook/thumbnail intentionally
# match db.variants.kind exactly so a variant's memory record and its
# structured row share the same vocabulary.
REF_TYPES = ("idea", "title", "hook", "thumbnail", "script", "competitor_video")


def _remember(ref_type: str, ref_id: str, text: str) -> None:
    if not text or not text.strip():
        return
    try:
        vector = emb.embed(text)
        # embed() returns a zero vector when the model is unavailable —
        # storing it would pollute semantic recall with "matches nothing" rows.
        if not vector.any():
            logger.debug(f"memory: skipping zero-vector embedding for {ref_type}:{ref_id}")
            return
        blob = emb.to_blob(vector)
        db.store_embedding(ref_type, ref_id, text, blob)
    except Exception as exc:
        logger.debug(f"memory: remember({ref_type}, {ref_id}) failed: {exc}")


def _recall(ref_type: str, query_text: str, top_k: int = 10,
            min_similarity: float = 0.3) -> list[dict]:
    """Generic semantic search over one ref_type. Returns [{ref_id, text, similarity}, ...]."""
    try:
        rows = db.get_embeddings(ref_type)
        if not rows:
            return []
        query_vec = emb.embed(query_text)
        matrix = np.stack([emb.from_blob(r["vector"]) for r in rows])
        sims = emb.cosine_similarity_batch(query_vec, matrix)
        ranked = sorted(zip(rows, sims), key=lambda x: x[1], reverse=True)
        return [
            {"ref_id": r["ref_id"], "text": r["text"], "similarity": round(float(s), 3)}
            for r, s in ranked if s >= min_similarity
        ][:top_k]
    except Exception as exc:
        logger.debug(f"memory: recall({ref_type}) failed: {exc}")
        return []


# ── Topic memory ──────────────────────────────────────────────────────────────

def remember_idea(keyword: str, idea_id: int) -> None:
    _remember("idea", str(idea_id), keyword)


def recall_similar_ideas(query: str, top_k: int = 10) -> list[dict]:
    """Past topics similar to *query*, joined back to their viral score / status."""
    hits = _recall("idea", query, top_k=top_k)
    ideas_by_id = {i.id: i for i in db.get_ideas(limit=1000)}
    out = []
    for h in hits:
        idea = ideas_by_id.get(int(h["ref_id"])) if h["ref_id"].isdigit() else None
        out.append({**h, "viral_score": idea.viral_score if idea else None,
                     "status": idea.status if idea else None})
    return out


# ── Competitor memory ──────────────────────────────────────────────────────────

def remember_competitor_video(video_id: str, title: str) -> None:
    _remember("competitor_video", video_id, title)


def recall_similar_competitor_videos(query: str, top_k: int = 10) -> list[dict]:
    """Has a tracked competitor already made something like this?"""
    return _recall("competitor_video", query, top_k=top_k)


# ── Title / Hook / Thumbnail memory (variant kind == ref_type) ────────────────

def remember_variant(slug: str, kind: str, variant_id: int, content: str) -> None:
    """kind must be one of 'title', 'hook', 'thumbnail'."""
    _remember(kind, f"{slug}:{variant_id}", content)


def _recall_variant_with_performance(kind: str, query: str, top_k: int) -> list[dict]:
    hits = _recall(kind, query, top_k=top_k)
    out = []
    for h in hits:
        slug = h["ref_id"].split(":")[0] if ":" in h["ref_id"] else None
        video = db.get_video(slug) if slug else None
        out.append({**h, "slug": slug,
                     "views": video.get("views") if video else None,
                     "ctr": video.get("ctr") if video else None})
    return out


def recall_similar_titles(query: str, top_k: int = 10) -> list[dict]:
    return _recall_variant_with_performance("title", query, top_k)


def recall_similar_hooks(query: str, top_k: int = 10) -> list[dict]:
    return _recall_variant_with_performance("hook", query, top_k)


def recall_similar_thumbnail_concepts(query: str, top_k: int = 10) -> list[dict]:
    return _recall_variant_with_performance("thumbnail", query, top_k)


# ── Script memory ─────────────────────────────────────────────────────────────

def remember_script(slug: str, script_text: str) -> None:
    # First ~2000 chars only — enough for semantic matching without bloating
    # the embeddings table with full ~1000-word scripts.
    _remember("script", slug, script_text[:2000])


def recall_similar_scripts(query: str, top_k: int = 5) -> list[dict]:
    return _recall("script", query, top_k=top_k)
