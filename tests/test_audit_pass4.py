"""Fourth audit pass — channel SEO apply/undo, self-optimization, rank checks, quota."""
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest


# ── Channel SEO formatting ──────────────────────────────────────────────────────

def _channel_seo():
    fastapi = pytest.importorskip("fastapi")   # web modules import fastapi
    from web import channel_seo
    return channel_seo


def test_channel_keywords_within_youtube_limit():
    cs = _channel_seo()
    out = cs.format_channel_keywords([f"ai tool number {i}" for i in range(100)] + ['bad"quote', "<x>"])
    assert len(out) <= 500
    assert '"ai tool number 0"' in out and "<" not in out


def test_channel_description_cleaned():
    cs = _channel_seo()
    d = cs.clean_channel_description("<b>Hello</b> " + "word " * 400)
    assert "<" not in d and len(d) <= 1000


# ── Self-optimization ───────────────────────────────────────────────────────────

def test_learnings_not_duplicated_each_cycle(monkeypatch):
    import db
    import self_optimize as so
    analysis = {"curiosity": {"avg_views": 3000, "avg_ctr": None, "n": 5},
                "how_to": {"avg_views": 1000, "avg_ctr": None, "n": 5}}
    monkeypatch.setattr(so, "analyze_variant_performance", lambda kind: analysis if kind == "title" else {})
    stored = []
    monkeypatch.setattr(db, "insert_learning", lambda scope, finding, confidence, evidence: stored.append(
        {"scope": scope, "finding": finding, "confidence": confidence, "evidence": evidence,
         "created_at": datetime.now(timezone.utc).isoformat()}) or len(stored))
    monkeypatch.setattr(db, "get_learnings", lambda scope=None, limit=50: list(reversed(stored)))
    first = so.refresh_learnings()
    second = so.refresh_learnings()           # same data → nothing new
    assert first == 2 and second == 0


def test_weighted_channel_average():
    import db
    import self_optimize as so
    # 1 video at 5,000 views vs 20 videos at 1,000: weighted avg ≈ 1,190 → the
    # 20-video category is NOT "underperforming" (it was, against the unweighted 3,000).
    analysis = {"rare": {"avg_views": 5_000, "avg_ctr": None, "n": 1},
                "common": {"avg_views": 1_000, "avg_ctr": None, "n": 20}}
    written = []
    with mock.patch.object(so, "analyze_variant_performance", side_effect=lambda k: analysis if k == "title" else {}), \
         mock.patch.object(db, "get_learnings", return_value=[]), \
         mock.patch.object(db, "insert_learning", side_effect=lambda *a, **k: written.append(a[1])):
        so.refresh_learnings()
    assert not any("common" in w for w in written)


def test_prompt_context_one_finding_per_category():
    import db
    import self_optimize as so
    rows = [{"finding": "curiosity wins", "confidence": "high", "created_at": f"2026-11-0{i}",
             "evidence": {"category": "curiosity"}} for i in range(1, 4)]
    rows.append({"finding": "how_to loses", "confidence": "medium", "created_at": "2026-11-01",
                 "evidence": {"category": "how_to"}})
    with mock.patch.object(db, "get_learnings", return_value=rows):
        ctx = so.get_prompt_evolution_context("title")
    assert ctx.count("curiosity wins") == 1 and "how_to loses" in ctx


# ── Rank checks / quota ─────────────────────────────────────────────────────────

def test_rank_check_skipped_while_video_is_scheduled(tmp_path):
    import channel_optimizer as co
    (tmp_path / "publish_at.txt").write_text((datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
    with mock.patch.object(co, "check_video_rank", side_effect=AssertionError("no search while private")):
        res = co.run_full_audit(tmp_path, "kw", video_id="abc")
    assert res["rank"] is None


def test_competition_score_respects_quota(tmp_path, monkeypatch):
    import recommend
    import yt_quota
    monkeypatch.setattr(recommend, "YOUTUBE_API_KEY", "k")
    monkeypatch.setattr(yt_quota, "_STATE_FILE", tmp_path / "q.json")
    yt_quota.note_error(Exception("quotaExceeded"))
    score, ev = recommend._competition_subscore("ai tools")
    assert score == 50.0 and "quota" in ev["note"]
