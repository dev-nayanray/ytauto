"""Unit tests for recommend.py — the Viral Score / Recommendation Engine."""
from unittest import mock

from conftest import TEST_PREFIX

import recommend


def test_weights_sum_to_one():
    assert abs(sum(recommend.WEIGHTS.values()) - 1.0) < 1e-6


def test_score_idea_end_to_end_with_mocked_io():
    with mock.patch.object(recommend, "_competition_subscore",
                            return_value=(80.0, {"total_results": 500, "top10_avg_subs": 2000})), \
         mock.patch.object(recommend, "_llm_judge", return_value={
             "ctr_potential": {"score": 70, "reason": "x"},
             "watch_time_potential": {"score": 65, "reason": "x"},
             "evergreen_value": {"score": 60, "reason": "x"},
             "audience_fit": {"score": 80, "reason": "x"},
             "recommendation_potential": {"score": 55, "reason": "x"},
             "monetization": {"score": 75, "reason": "x"},
         }), \
         mock.patch.object(recommend, "_subscriber_conversion_subscore", return_value=(60.0, {})), \
         mock.patch.object(recommend, "_trend_momentum_subscore", return_value=(70.0, {})):
        idea = recommend.score_idea(f"{TEST_PREFIX}low competition topic",
                                     source=f"{TEST_PREFIX}unit")
        assert 0 <= idea.final_score <= 100
        assert idea.decision in ("auto_queue", "review", "reject")
        assert idea.idea_id is not None


def test_score_idea_rejects_below_floor():
    with mock.patch.object(recommend, "_competition_subscore", return_value=(5.0, {})), \
         mock.patch.object(recommend, "_llm_judge", return_value={
             k: {"score": 10, "reason": "weak"} for k in recommend._JUDGED_FACTORS
         }), \
         mock.patch.object(recommend, "_subscriber_conversion_subscore", return_value=(10.0, {})), \
         mock.patch.object(recommend, "_trend_momentum_subscore", return_value=(10.0, {})):
        idea = recommend.score_idea(f"{TEST_PREFIX}oversaturated topic",
                                     source=f"{TEST_PREFIX}unit")
        assert idea.decision == "reject"
        assert idea.final_score < recommend.REJECT_BELOW


def test_score_and_rank_candidates_skips_recently_scored():
    kw = f"{TEST_PREFIX}already scored keyword"
    with mock.patch.object(recommend, "_competition_subscore", return_value=(70.0, {})), \
         mock.patch.object(recommend, "_llm_judge", return_value={}), \
         mock.patch.object(recommend, "_subscriber_conversion_subscore", return_value=(50.0, {})), \
         mock.patch.object(recommend, "_trend_momentum_subscore", return_value=(50.0, {})):
        first = recommend.score_and_rank_candidates(
            [(kw, 60.0)], source=f"{TEST_PREFIX}unit", top_k=5)
        assert len(first) == 1
        # Second call within the dedup window should skip it entirely
        second = recommend.score_and_rank_candidates(
            [(kw, 60.0)], source=f"{TEST_PREFIX}unit", top_k=5)
        assert len(second) == 0
