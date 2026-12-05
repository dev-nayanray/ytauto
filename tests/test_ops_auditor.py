"""AI Operations Manager — Phase 3: video / channel scorecards and trend opportunities."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from ops import auditor, inventory, tools


def _vid(root, slug, seo=None, thumb=None, **markers):
    d = root / slug
    d.mkdir(parents=True)
    (d / "video.mp4").write_bytes(b"x")
    if seo is not None:
        (d / "seo.json").write_text(json.dumps(seo), encoding="utf-8")
    if thumb is not None:
        thumb.save(d / "thumbnail.jpg", "JPEG")
    for name, text in markers.items():
        (d / name.replace("__", ".")).write_text(text, encoding="utf-8")
    return d


def _good_thumb():
    im = Image.new("RGB", (1280, 720), (230, 230, 230))
    for x in range(0, 1280, 80):
        for y in range(0, 720, 80):
            if (x // 80 + y // 80) % 2:
                im.paste((20, 20, 20), (x, y, x + 80, y + 80))
    return im


GOOD_SEO = {"title": "How to Use ChatGPT to Write Emails in 5 Minutes",
            "description": "Learn how to use ChatGPT to write emails fast. " * 6,
            "tags": ["chatgpt emails", "ai writing", "chatgpt tutorial"], "hashtags": ["#ChatGPT"]}


@pytest.fixture
def roots(tmp_path, monkeypatch):
    r = {"main": tmp_path / "main", "meditation": tmp_path / "med", "tutorial": tmp_path / "tut"}
    for p in r.values():
        p.mkdir()
    monkeypatch.setattr(inventory, "pipeline_roots", lambda: r)
    return r


def test_seo_limits():
    score, issues = auditor.check_seo({}, GOOD_SEO)
    assert score == 100 and issues == []
    bad = {"title": "X" * 120, "description": "short", "tags": ["t" * 60] * 10, "hashtags": ["#a"] * 20}
    score, issues = auditor.check_seo({}, bad)
    texts = " ".join(i["issue"] for i in issues)
    assert "over 100" in texts and "limit 500" in texts and "15" in texts and "thin" in texts
    assert score < 40
    assert auditor.check_seo({}, {})[0] == 0


def test_thumbnail_checks(tmp_path):
    p = tmp_path / "t.jpg"
    _good_thumb().save(p)
    score, issues, info = auditor.check_thumbnail({"thumbnail_path": str(p)})
    assert score == 100 and info["width"] == 1280
    Image.new("RGB", (640, 640), (5, 5, 5)).save(p)
    score, issues, _ = auditor.check_thumbnail({"thumbnail_path": str(p)})
    texts = " ".join(i["issue"] for i in issues)
    assert "1280x720" in texts and "16:9" in texts and "dark" in texts and score <= 40
    assert auditor.check_thumbnail({"thumbnail_path": ""})[0] == 0


def test_originality_flags_near_duplicates(roots):
    _vid(roots["meditation"], "med_20261201_rain_sleep_60m",
         {"title": "Rain Sounds for Deep Sleep 8 Hours Dark Screen", "description": "Relax " * 50})
    _vid(roots["meditation"], "med_20261202_rain_sleep_60m",
         {"title": "Rain Sounds for Deep Sleep 8 Hours Dark Screen", "description": "Relax " * 50})
    card = auditor.video_scorecard("med_20261202_rain_sleep_60m")
    assert card["areas"]["originality"] <= 40
    assert any(i["area"] == "originality" and i["severity"] == "high" for i in card["issues"])


def test_video_scorecard_good_video(roots):
    _vid(roots["main"], "pytest_good", GOOD_SEO, _good_thumb())
    card = auditor.video_scorecard("pytest_good")
    assert card["grade"] in ("A", "B") and card["areas"]["seo"] == 100
    assert card["areas"]["performance"] is None   # unpublished: not scored
    assert auditor.video_scorecard("nope")["error"]


def test_policy_issue_lowers_score(roots, monkeypatch):
    import content_policy
    monkeypatch.setattr(content_policy, "check_text",
                        lambda text: content_policy.PolicyResult(ok=False, issues=[("medical", "cure claim")]))
    _vid(roots["main"], "pytest_policy", GOOD_SEO, _good_thumb())
    card = auditor.video_scorecard("pytest_policy")
    assert card["areas"]["policy"] == 20 and card["issues"][0]["severity"] == "high"


def test_audit_recent_and_tool_registration(roots):
    _vid(roots["main"], "pytest_a", GOOD_SEO, _good_thumb())
    _vid(roots["tutorial"], "pytest_b", {"title": "Hi", "description": ""})
    out = auditor.audit_recent("all", 10)
    assert out["count"] == 2 and out["worst"][0]["slug"] == "pytest_b"
    tools.load_all()
    for name in ("audit_video", "audit_recent_videos", "audit_channel", "trend_opportunities"):
        assert tools.REGISTRY[name].tier == "read"


def test_channel_scorecard_cadence(roots, monkeypatch):
    import channels
    monkeypatch.setattr(channels, "resolve", lambda r: "UC_pytest" if r in ("main", "meditation") else None)
    monkeypatch.setattr(channels, "channel_title", lambda c: "Pytest Channel")
    monkeypatch.setattr(channels, "overview", lambda refresh=False: {"channels": [
        {"id": "UC_pytest", "error": None, "live": {"subscribers": 250, "views": 9000, "videos": 12}}]})
    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    _vid(roots["meditation"], "med_20261101_night_sky_60m", GOOD_SEO, _good_thumb(),
         uploaded__txt="vid1", publish_at__txt=old)
    _vid(roots["meditation"], "med_20261102_deep_sleep_60m", GOOD_SEO, _good_thumb())
    card = auditor.channel_scorecard("meditation")
    assert card["pipelines"] == ["meditation"]
    assert card["days_since_last_upload"] == 20 and card["uploads_last_30_days"] == 1
    assert card["backlog_ready"] == 1 and card["subscribers"] == 250
    assert card["ypp"]["subscribers_pct"] == 25.0
    assert any("Upload more regularly" in r for r in card["recommendations"])
    assert card["health_score"] < 70
    opp = auditor.trend_opportunities("meditation")
    assert "night_sky" not in opp["unused_themes"] and "deep_sleep" not in opp["unused_themes"]
