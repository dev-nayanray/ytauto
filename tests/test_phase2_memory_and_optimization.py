"""Unit tests for Phase 2 (AI Memory, prompt versioning, self-optimization, A/B testing)
and Phase 3 (Growth Intelligence) modules."""
import importlib.util
import random
from unittest import mock

import pytest

_needs_model = pytest.mark.skipif(
    importlib.util.find_spec("sentence_transformers") is None,
    reason="sentence-transformers not installed (semantic embedding tests need the real model)",
)

from conftest import TEST_PREFIX

import ab_testing
import db
import embeddings as emb
import growth_intelligence as gi
import memory
import prompt_registry
import self_optimize


# ── embeddings.py ────────────────────────────────────────────────────────────────

def test_embed_returns_correct_shape():
    vec = emb.embed("best ai tools for beginners")
    assert vec.shape == (emb.EMBEDDING_DIM,)


def test_embed_empty_text_returns_zero_vector():
    vec = emb.embed("")
    assert (vec == 0).all()


@_needs_model
def test_blob_roundtrip_preserves_vector():
    vec = emb.embed("some sample text")
    blob = emb.to_blob(vec)
    recovered = emb.from_blob(blob)
    assert emb.cosine_similarity(vec, recovered) > 0.999


@_needs_model
def test_cosine_similarity_identical_vectors_is_one():
    vec = emb.embed("identical text")
    assert abs(emb.cosine_similarity(vec, vec) - 1.0) < 1e-4


@_needs_model
def test_semantically_similar_text_scores_higher_than_unrelated():
    query = emb.embed("how to use chatgpt for beginners")
    similar = emb.embed("chatgpt tutorial for new users")
    unrelated = emb.embed("best recipes for chocolate cake")
    assert emb.cosine_similarity(query, similar) > emb.cosine_similarity(query, unrelated)


# ── memory.py ────────────────────────────────────────────────────────────────────

@_needs_model
def test_recall_similar_ideas_ranks_by_semantic_match():
    i1 = db.insert_idea(f"{TEST_PREFIX}how to use chatgpt for beginners", source=f"{TEST_PREFIX}mem")
    i2 = db.insert_idea(f"{TEST_PREFIX}best python automation tools", source=f"{TEST_PREFIX}mem")
    memory.remember_idea(f"{TEST_PREFIX}how to use chatgpt for beginners", i1)
    memory.remember_idea(f"{TEST_PREFIX}best python automation tools", i2)

    results = memory.recall_similar_ideas("chatgpt tutorial for new users", top_k=5)
    assert len(results) >= 1
    assert "chatgpt" in results[0]["text"].lower()

    with db.get_conn() as c:
        c.execute("DELETE FROM embeddings WHERE ref_id IN (?,?)", (str(i1), str(i2)))


def test_recall_with_no_data_returns_empty_list():
    results = memory.recall_similar_titles(f"{TEST_PREFIX}nonexistent query xyz123", top_k=5)
    assert results == [] or all(r["similarity"] < 1.0 for r in results)


# ── prompt_registry.py ───────────────────────────────────────────────────────────

def test_prompt_version_stable_for_same_template():
    v1 = prompt_registry.version_of("template A")
    v2 = prompt_registry.version_of("template A")
    v3 = prompt_registry.version_of("template B")
    assert v1 == v2
    assert v1 != v3


def test_track_records_new_version_once():
    name = f"{TEST_PREFIX}prompt"
    prompt_registry.track(name, "hello world")
    prompt_registry.track(name, "hello world")   # duplicate — should not create a second row
    history = prompt_registry.history(name)
    assert len(history) == 1
    with db.get_conn() as c:
        c.execute("DELETE FROM prompt_versions WHERE name=?", (name,))


# ── self_optimize.py ─────────────────────────────────────────────────────────────

def test_refresh_learnings_flags_over_and_under_performing_categories():
    for i in range(5):
        slug = f"{TEST_PREFIX}so_curiosity_{i}"
        db.upsert_video(slug, keyword=slug, views=1000 + i * 10)
        ids = db.insert_variants_bulk(slug, "title", [{"content": "x", "score": 80, "category": f"{TEST_PREFIX}curiosity"}])
        db.mark_variant_chosen(ids[0])
    for i in range(4):
        slug = f"{TEST_PREFIX}so_howto_{i}"
        db.upsert_video(slug, keyword=slug, views=100 + i * 5)
        ids = db.insert_variants_bulk(slug, "title", [{"content": "y", "score": 60, "category": f"{TEST_PREFIX}how_to"}])
        db.mark_variant_chosen(ids[0])

    analysis = self_optimize.analyze_variant_performance("title")
    assert analysis[f"{TEST_PREFIX}curiosity"]["avg_views"] > analysis[f"{TEST_PREFIX}how_to"]["avg_views"]

    n = self_optimize.refresh_learnings()
    assert n >= 2
    ctx = self_optimize.get_prompt_evolution_context("title")
    assert "outperforms" in ctx or "underperforms" in ctx

    with db.get_conn() as c:
        c.execute("DELETE FROM learnings WHERE scope='title_pattern' AND finding LIKE ?", (f"%{TEST_PREFIX}%",))


# ── ab_testing.py ────────────────────────────────────────────────────────────────

def test_select_with_experiment_never_explores_with_one_candidate():
    for _ in range(20):
        idx, is_exp = ab_testing.select_with_experiment(1)
        assert idx == 0 and is_exp is False


def test_select_with_experiment_explores_roughly_epsilon_fraction():
    random.seed(7)
    results = [ab_testing.select_with_experiment(5) for _ in range(500)]
    experiment_rate = sum(1 for _, is_exp in results if is_exp) / len(results)
    assert 0.08 < experiment_rate < 0.25   # loose bound around EPSILON=0.15


# ── growth_intelligence.py ───────────────────────────────────────────────────────

def test_summary_does_not_crash_with_no_data():
    result = gi.summary()
    assert set(result.keys()) == {
        "publish_tomorrow", "highest_viral_probability_topic", "best_title_pattern",
        "best_hook_pattern", "trending_thumbnail_style", "exploding_competitors",
        "low_competition_opportunities", "audience_requested_content",
    }


def test_highest_viral_probability_topic_picks_the_max():
    db.insert_idea(f"{TEST_PREFIX}gi low", source=f"{TEST_PREFIX}gi", viral_score=40.0)
    db.insert_idea(f"{TEST_PREFIX}gi high", source=f"{TEST_PREFIX}gi", viral_score=90.0)
    best = gi.highest_viral_probability_topic()
    assert best is not None
    assert best["viral_score"] == 90.0


def test_ask_falls_back_to_raw_json_without_api_key():
    with mock.patch.object(gi, "ANTHROPIC_API_KEY", ""):
        answer = gi.ask("what should I publish tomorrow?")
        assert "publish_tomorrow" in answer
