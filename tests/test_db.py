"""Unit tests for db.py — the shared SQLite data layer every v3 engine depends on."""
from conftest import TEST_PREFIX

import db


def test_insert_and_get_idea():
    idea_id = db.insert_idea(f"{TEST_PREFIX}kw one", source=f"{TEST_PREFIX}unit",
                              pillar="ai_tools", viral_score=72.5,
                              sub_scores={"trend_momentum": 80})
    assert idea_id > 0
    db.update_idea_status(idea_id, "queued")
    queued = db.get_ideas(status="queued")
    assert any(i.id == idea_id for i in queued)


def test_idea_exists_dedup_window():
    kw = f"{TEST_PREFIX}dedupe keyword"
    assert db.idea_exists(kw, days=14) is False
    db.insert_idea(kw, source=f"{TEST_PREFIX}unit", viral_score=50.0)
    assert db.idea_exists(kw, days=14) is True


def test_variants_bulk_and_choose():
    slug = f"{TEST_PREFIX}variant_slug"
    ids = db.insert_variants_bulk(slug, "title", [
        {"content": "Title A", "score": 80.0, "category": "curiosity"},
        {"content": "Title B", "score": 60.0, "category": "how_to"},
    ])
    assert len(ids) == 2
    db.mark_variant_chosen(ids[0])
    stored = db.get_variants(slug, "title")
    chosen = [v for v in stored if v["chosen"]]
    assert len(chosen) == 1
    assert chosen[0]["content"] == "Title A"


def test_upsert_video_roundtrip():
    slug = f"{TEST_PREFIX}video_slug"
    db.upsert_video(slug, keyword="test kw", views=100, ctr=0.05,
                     retention_curve=[{"t_pct": 0, "retention_pct": 100}],
                     traffic_sources={"SUGGESTED": 10})
    video = db.get_video(slug)
    assert video is not None
    assert video["views"] == 100
    assert video["retention_curve"][0]["retention_pct"] == 100

    # Update should not clobber unspecified fields
    db.upsert_video(slug, likes=5)
    video2 = db.get_video(slug)
    assert video2["views"] == 100
    assert video2["likes"] == 5


def test_learnings_roundtrip():
    db.insert_learning(f"{TEST_PREFIX}title_pattern", "curiosity titles win",
                        confidence="medium", evidence={"n": 5})
    rows = db.get_learnings(scope=f"{TEST_PREFIX}title_pattern")
    assert len(rows) == 1
    assert rows[0]["finding"] == "curiosity titles win"


def test_gate_log_roundtrip():
    slug = f"{TEST_PREFIX}gate_slug"
    db.log_gate_result(slug, True, {"viral_score": True})
    hist = db.get_gate_history(slug)
    assert len(hist) == 1
    assert hist[0]["passed"] == 1
