"""Third audit pass — LLM score parsing, truncated scripts, Pexels 429, goals."""
from types import SimpleNamespace
from unittest import mock

import pytest

import llm_json


# ── LLM JSON parsing ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("v,expected", [(3, 3), ("3", 3), (3.0, 3), ("x", None), (None, None), (True, None), (-1, None)])
def test_as_index(v, expected):
    assert llm_json.as_index(v) == expected


@pytest.mark.parametrize("v,expected", [(8, 8), ("8/10", 8), ("9.5", 9.5), ("high", 5), (None, 5), (42, 10), (-3, 0)])
def test_as_score_clamps_and_defaults(v, expected):
    assert llm_json.as_score(v, 0, 10, 5) == expected


def _msg(text, stop="end_turn"):
    return SimpleNamespace(content=[SimpleNamespace(text=text)], stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=1, output_tokens=1))


def test_title_scores_with_string_indexes_are_not_lost():
    import titles
    batch = [{"content": "A"}, {"content": "B"}]
    reply = '{"scores": [{"index": "0", "search_match": "9", "curiosity_gap": 8, "emotional_charge": 7,' \
            ' "truthfulness": 9, "length_fit": "8/10"}, {"index": 1, "search_match": "n/a"}]}'
    client = mock.MagicMock()
    client.messages.create.return_value = _msg(reply)
    with mock.patch.object(titles, "_client", return_value=client):
        scores = titles._score_batch(batch, "kw", "")
    assert scores[0]["total"] == 82.0          # used to be dropped → neutral 50
    assert 1 in scores                         # junk value defaulted, batch not discarded


def test_unscored_variants_do_not_count_for_the_gate():
    import db
    import quality_gate as qg
    slug = "pytest_unscored_title"
    ids = db.insert_variants_bulk(slug, "title", [{"content": "t", "score": 50.0, "sub_scores": {"unscored": True}}])
    db.mark_variant_chosen(ids[0])
    assert qg._get_chosen_variant_score(slug, "title") is None


def test_duplicate_titles_across_categories_scored_once():
    import titles
    with mock.patch.object(titles, "generate_titles_for_category",
                           return_value=["Same Title Here", "same   title here", "Other title text"]):
        out = titles.generate_all_titles("kw", "", n_per_category=3)
    assert len(out) == 2


# ── Truncated scripts ───────────────────────────────────────────────────────────

def test_truncated_draft_is_rejected():
    import script
    client = mock.MagicMock()
    client.messages.create.return_value = _msg("Welcome to the video. Today we", stop="max_tokens")
    with mock.patch.object(script, "_client", return_value=client):
        with pytest.raises(RuntimeError):
            script._generate_draft("kw", "", "", "slug")


def test_truncated_retention_pass_keeps_draft():
    import script
    draft = "word " * 900
    client = mock.MagicMock()
    client.messages.create.return_value = _msg("word " * 700, stop="max_tokens")   # 78% — used to be accepted
    with mock.patch.object(script, "_client", return_value=client):
        assert script.retention_optimization_pass(draft, "kw") == draft


def test_output_token_budget_scales_with_length():
    import script
    assert script._output_tokens_for(900) == 4096
    assert script._output_tokens_for(4000) > 8000
    assert script._output_tokens_for(100_000) == 16_000


# ── Pexels rate limit ───────────────────────────────────────────────────────────

def test_pexels_429_is_retried(monkeypatch):
    import visuals
    calls = []

    class R:
        def __init__(self, code):
            self.status_code, self.headers = code, {"Retry-After": "1"}
        def raise_for_status(self):
            pass
        def json(self):
            return {"videos": [{"id": 1}]}
    monkeypatch.setattr(visuals.requests, "get", lambda *a, **k: calls.append(1) or R(429 if len(calls) == 1 else 200))
    monkeypatch.setattr(visuals.time, "sleep", lambda s: None)
    assert visuals._search_pexels("ai", 5) == [{"id": 1}]
    assert len(calls) == 2


# ── Goals ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def fresh_goals():
    import state_store
    state_store.save("goals", [])
    yield
    state_store.save("goals", [])


def test_cost_limit_goal_does_not_complete_at_month_start(fresh_goals):
    import goals
    goals.create_goal("cost_limit", 20, title="API cost under $20", deadline="2999-01-31")
    done = goals.check_all_goals({"monthly_api_cost": 0.0})
    assert done == []
    assert goals.load_goals()[0]["status"] == goals.STATUS_ACTIVE


def test_cost_limit_goal_fails_when_exceeded_and_completes_after_period(fresh_goals):
    import goals
    goals.create_goal("cost_limit", 20, title="over", deadline="2999-01-31")
    goals.check_all_goals({"monthly_api_cost": 25.0})
    assert goals.load_goals()[0]["status"] == goals.STATUS_FAILED
    goals.create_goal("cost_limit", 20, title="past", deadline="2000-01-31")
    done = goals.check_all_goals({"monthly_api_cost": 5.0})
    assert [g["title"] for g in done] == ["past"]


def test_normal_goal_completes(fresh_goals):
    import goals
    goals.create_goal("subscriber", 100, title="100 subs")
    done = goals.check_all_goals({"subscribers": 150})
    assert len(done) == 1
