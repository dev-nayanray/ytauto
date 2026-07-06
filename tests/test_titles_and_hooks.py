"""Unit tests for titles.py (Title AI) and hooks.py (Hook Optimizer)."""
from unittest import mock

from conftest import TEST_PREFIX

import titles
import hooks
import db


def test_title_engine_scores_and_selects_best():
    fake_candidates = [{"content": f"{cat} title example", "category": cat}
                        for cat in titles.CATEGORIES]

    def fake_score_batch(batch, keyword, script_summary, slug=""):
        # Real _score_batch is keyed by index (see titles.py's module docstring
        # on why — exact-string matching against the model's echoed text proved
        # fragile in a real run), so the fake must match that contract.
        return {i: {"search_match": 7, "curiosity_gap": 6, "emotional_charge": 5,
                     "truthfulness": 9, "length_fit": 8, "total": 60 + i}
                for i in range(len(batch))}

    slug = f"{TEST_PREFIX}title_slug"
    with mock.patch.object(titles, "generate_all_titles", return_value=fake_candidates), \
         mock.patch.object(titles, "_score_batch", side_effect=fake_score_batch):
        result = titles.run_title_engine("ai tools for beginners", slug=slug)
        assert result["all_count"] == len(titles.CATEGORIES)
        assert len(result["top"]) == titles.TOP_N_DEFAULT
        scores = [t["score"] for t in result["top"]]
        assert scores == sorted(scores, reverse=True)

    stored = db.get_variants(slug, "title")
    assert len(stored) == len(titles.CATEGORIES)
    assert sum(1 for v in stored if v["chosen"]) == 1


def test_title_engine_falls_back_without_api_key():
    with mock.patch.object(titles, "ANTHROPIC_API_KEY", ""):
        result = titles.run_title_engine("some topic", slug=f"{TEST_PREFIX}fallback_slug")
        assert result["all_count"] in (0, 1)
        assert result["top"]


def test_hook_engine_scores_and_selects_best():
    fake_candidates = [{"content": f"{cat} hook example", "category": cat}
                        for cat in hooks.HOOK_TYPES]

    def fake_score_hooks(cands, keyword, slug=""):
        for i, h in enumerate(cands):
            h["sub_scores"] = {"drop_off_probability": 30, "ctr_influence": 60,
                                "curiosity_score": 70 + i % 3, "engagement_score": 50}
            h["score"] = round((100 - 30) * 0.35 + 60 * 0.25 + (70 + i % 3) * 0.25 + 50 * 0.15, 1)
        return cands

    slug = f"{TEST_PREFIX}hook_slug"
    with mock.patch.object(hooks, "generate_all_hooks", return_value=fake_candidates), \
         mock.patch.object(hooks, "score_hooks", side_effect=fake_score_hooks):
        result = hooks.run_hook_engine("ai tools for beginners", slug=slug, top_n=3)
        assert len(result["top"]) == 3
        scores = [h["score"] for h in result["top"]]
        assert scores == sorted(scores, reverse=True)

    stored = db.get_variants(slug, "hook")
    assert len(stored) == len(hooks.HOOK_TYPES)
    assert sum(1 for v in stored if v["chosen"]) == 1


def test_hooks_per_type_ceiling_division():
    assert hooks._hooks_per_type(25) == 3   # ceil(25/11) == 3
    assert hooks._hooks_per_type(11) == 1
