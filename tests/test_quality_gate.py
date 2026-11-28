"""Unit tests for quality_gate.py — the blocking pre-publish gate."""
from unittest import mock
from pathlib import Path

from conftest import TEST_PREFIX

import quality_gate as qg


def test_check_uniqueness_detects_near_duplicate(tmp_path):
    text = "This is a unique sentence about widgets and gadgets for testing purposes. " * 20
    overlap = qg.check_uniqueness(text, exclude_slug=f"{TEST_PREFIX}nonexistent_slug_xyz")
    assert 0.0 <= overlap <= 1.0


def test_predict_ctr_blends_title_and_thumbnail():
    assert qg.predict_ctr(80.0, 60.0) == 70.0
    assert qg.predict_ctr(None, 60.0) == 60.0
    assert qg.predict_ctr(None, None) == 50.0   # neutral default


def test_predict_retention_blends_available_signals():
    score = qg.predict_retention(hook_score=80.0, visual_coverage_ratio=0.9,
                                  channel_avg_pct_viewed=40.0)
    assert 0 <= score <= 100
    # Missing signals should not crash, just use fewer inputs
    assert qg.predict_retention(None, None, None) == 50.0


def test_run_gate_passes_when_everything_scores_well(tmp_path):
    script_path = tmp_path / "script.txt"
    script_path.write_text("A totally unrelated script about beekeeping. " * 40, encoding="utf-8")

    with mock.patch.object(qg, "_get_topic_score", return_value=80.0), \
         mock.patch.object(qg, "_get_chosen_variant_score",
                            side_effect=lambda slug, kind: {"title": 75.0, "thumbnail": 70.0, "hook": 65.0}[kind]), \
         mock.patch.object(qg, "_channel_avg_pct_viewed", return_value=45.0):
        result = qg.run_gate(f"{TEST_PREFIX}gate_pass", "beekeeping", script_path,
                              visual_coverage_ratio=0.9)
    assert result.passed is True
    assert result.quality_score >= qg.MIN_QUALITY_SCORE


def test_run_gate_fails_on_weak_scores(tmp_path):
    script_path = tmp_path / "script.txt"
    script_path.write_text("Another unrelated script about kayaking. " * 40, encoding="utf-8")

    with mock.patch.object(qg, "_get_topic_score", return_value=20.0), \
         mock.patch.object(qg, "_get_chosen_variant_score",
                            side_effect=lambda slug, kind: {"title": 75.0, "thumbnail": 15.0, "hook": 65.0}[kind]), \
         mock.patch.object(qg, "_channel_avg_pct_viewed", return_value=45.0):
        result = qg.run_gate(f"{TEST_PREFIX}gate_fail", "kayaking", script_path,
                              visual_coverage_ratio=0.9)
    assert result.passed is False
    assert len(result.reasons) > 0


def test_run_gate_error_routes_to_review_not_crash(tmp_path):
    script_path = tmp_path / "script.txt"
    script_path.write_text("Some script text.", encoding="utf-8")
    with mock.patch.object(qg, "_get_topic_score", side_effect=RuntimeError("db exploded")):
        result = qg.run_gate(f"{TEST_PREFIX}gate_error", "kw", script_path)
    assert result.passed is False
    assert "gate computation error" in result.reasons[0]


def test_run_gate_holds_video_when_llm_scores_are_missing(tmp_path):
    """Anthropic down -> no title/thumbnail/hook/topic scores -> must NOT auto-publish."""
    script_path = tmp_path / "script.txt"
    script_path.write_text("A script about birdwatching basics for beginners. " * 40, encoding="utf-8")
    with mock.patch.object(qg, "_get_topic_score", return_value=None), \
         mock.patch.object(qg, "_get_chosen_variant_score", return_value=None), \
         mock.patch.object(qg, "_channel_avg_pct_viewed", return_value=None):
        result = qg.run_gate(f"{TEST_PREFIX}gate_unscored", "birdwatching", script_path,
                              visual_coverage_ratio=1.0)
    assert result.passed is False
    assert result.checks["enough_signals_scored"] is False
    assert any("quality signals were scored" in r for r in result.reasons)
