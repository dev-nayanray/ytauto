"""Multi-channel support for Goals, Agent Intelligence, and Review Queue."""
from __future__ import annotations

import asyncio
import json

import agent_memory
import channels
import goals
from meditation import settings as ms
from web import core as web_core, growth as web_growth, review as web_review, youtube as web_yt


class _Req:
    def __init__(self, body=None):
        self._body = body if body is not None else {}

    async def json(self):
        return self._body


# ── Goals (multi-channel isolation & per-channel checking/analysis) ───────────

def test_goals_are_isolated_per_channel_and_check_independently(tmp_path, monkeypatch):
    import state_store
    store: dict = {}
    monkeypatch.setattr(state_store, "load", lambda k, default=None, legacy=None: store.get(k, [] if default is None else default))
    monkeypatch.setattr(state_store, "save", lambda k, val: store.__setitem__(k, val))

    def _update(k, fn, default=None, legacy=None):
        cur = store.get(k, list(default) if isinstance(default, list) else default)
        store[k] = fn(cur)
        return store[k]

    monkeypatch.setattr(state_store, "update", _update)
    monkeypatch.setattr(channels, "resolve", lambda cid: {
        "main": "UC_TECH", "meditation": "UC_CALM",
        "UC_TECH": "UC_TECH", "UC_CALM": "UC_CALM",
    }.get(cid, cid))

    # Legacy goal (no channel_id) belongs to main channel
    g_main = goals.create_goal("subscriber", 1000, title="Main 1k subs")
    g_calm = goals.create_goal("subscriber", 500, title="SereneScape 500 subs", channel_id="UC_CALM")

    assert [g["id"] for g in goals.load_goals("UC_TECH")] == [g_main["id"]]
    assert [g["id"] for g in goals.load_goals("UC_CALM")] == [g_calm["id"]]
    assert len(goals.load_goals("all")) == 2

    # Checking SereneScape's stats completes ONLY SereneScape's goal, not Main's!
    newly_calm = goals.check_all_goals({"subscribers": 600}, channel_id="UC_CALM")
    assert [g["id"] for g in newly_calm] == [g_calm["id"]]
    assert goals.get_goal(g_calm["id"])["status"] == goals.STATUS_COMPLETED
    assert goals.get_goal(g_main["id"])["status"] == goals.STATUS_ACTIVE
    assert goals.get_goal(g_main["id"])["current"] == 0.0

    # Smart goal generation for UC_CALM creates goals tagged to UC_CALM only
    res = goals.analyze_and_generate_goals({"subscribers": 600, "watch_hours": 100, "upload_count": 4},
                                           channel_id="UC_CALM")
    assert len(res["created"]) >= 3
    assert all(g.get("channel_id") == "UC_CALM" for g in res["created"])
    # Main channel still only has its 1 original goal
    assert len(goals.load_goals("UC_TECH")) == 1


def test_goals_api_routes_respect_channel_param(tmp_path, monkeypatch):
    import state_store
    store: dict = {}
    monkeypatch.setattr(state_store, "load", lambda k, default=None, legacy=None: store.get(k, [] if default is None else default))
    monkeypatch.setattr(state_store, "save", lambda k, val: store.__setitem__(k, val))
    monkeypatch.setattr(channels, "resolve", lambda cid: {
        "main": "UC_TECH", "meditation": "UC_CALM",
        "UC_TECH": "UC_TECH", "UC_CALM": "UC_CALM",
    }.get(cid, cid))
    monkeypatch.setattr(channels, "channel_title", lambda cid: "SereneScape" if cid in ("meditation", "UC_CALM") else "Code Creativity Bd")

    async def _nob(msg):
        return None
    monkeypatch.setattr(web_core, "_broadcast", _nob)

    asyncio.run(web_growth.create_goal_endpoint(_Req({"type": "upload_count", "target": 20, "channel_id": "UC_TECH"})))
    asyncio.run(web_growth.create_goal_endpoint(_Req({"type": "upload_count", "target": 50, "channel_id": "UC_CALM"})))

    r_tech = json.loads(asyncio.run(web_growth.get_goals(channel="UC_TECH")).body)
    r_calm = json.loads(asyncio.run(web_growth.get_goals(channel="UC_CALM")).body)
    assert r_tech["total"] == 1 and r_tech["goals"][0]["target"] == 20 and r_tech["channel_title"] == "Code Creativity Bd"
    assert r_calm["total"] == 1 and r_calm["goals"][0]["target"] == 50 and r_calm["channel_title"] == "SereneScape"


# ── Agent Intelligence (per-channel memory & YouTube learning) ────────────────

def test_agent_memory_isolates_channels_and_insights(monkeypatch):
    import state_store
    store: dict = {}
    monkeypatch.setattr(state_store, "load", lambda k, default=None, legacy=None: store.get(k, dict(default) if isinstance(default, dict) else default))
    monkeypatch.setattr(state_store, "save", lambda k, val: store.__setitem__(k, val))
    monkeypatch.setattr(channels, "resolve", lambda cid: {
        "main": "UC_TECH", "meditation": "UC_CALM",
        "UC_TECH": "UC_TECH", "UC_CALM": "UC_CALM",
    }.get(cid, cid))

    agent_memory.record_batch([
        {"slug": "wp_1", "keyword": "wordpress plugin development", "views": 500, "likes": 25, "comments": 5, "upload_date": "2026-12-01"},
        {"slug": "wp_2", "keyword": "wordpress woocommerce speed", "views": 700, "likes": 35, "comments": 8, "upload_date": "2026-12-02"},
    ], channel_id="UC_TECH")

    agent_memory.record_batch([
        {"slug": "med_1", "keyword": "heavy rain sounds deep sleep", "views": 4000, "likes": 200, "comments": 15, "upload_date": "2026-12-01"},
        {"slug": "med_2", "keyword": "gentle rain window sleep", "views": 6000, "likes": 300, "comments": 20, "upload_date": "2026-12-02"},
    ], channel_id="UC_CALM")

    tech_topics = [t["topic"] for t in agent_memory.get_top_topics(10, channel_id="UC_TECH")]
    calm_topics = [t["topic"] for t in agent_memory.get_top_topics(10, channel_id="UC_CALM")]
    assert "wordpress" in tech_topics and "rain" not in tech_topics
    assert "rain" in calm_topics and "wordpress" not in calm_topics
    assert agent_memory.get_insights(channel_id="UC_TECH")["avg_views"] == 600
    assert agent_memory.get_insights(channel_id="UC_CALM")["avg_views"] == 5000

    # API endpoint returns channel-scoped insights
    monkeypatch.setattr(channels, "channel_title", lambda cid: "SereneScape" if cid in ("meditation", "UC_CALM") else "Code Creativity Bd")
    res = json.loads(asyncio.run(web_growth.get_agent_insights(channel="UC_CALM")).body)
    assert res["channel_title"] == "SereneScape"
    assert res["memory_size"] == 2
    assert res["insights"]["avg_views"] == 5000


def test_agent_learns_from_non_main_channel_uploads_playlist(monkeypatch):
    class _Exec:
        def __init__(self, v):
            self.v = v

        def execute(self):
            return self.v

    class _FakeYT:
        def channels(self):
            return type("C", (), {"list": lambda self, **k: _Exec({"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU_CALM"}}}]})})()

        def playlistItems(self):
            return type("P", (), {"list": lambda self, **k: _Exec({"items": [{"contentDetails": {"videoId": "vidCalm0001"}}]})})()

        def videos(self):
            return type("V", (), {"list": lambda self, **k: _Exec({"items": [{
                "id": "vidCalm0001",
                "snippet": {"title": "8 Hours Heavy Rain on Window", "publishedAt": "2026-12-02T10:00:00Z"},
                "statistics": {"viewCount": "3200", "likeCount": "140", "commentCount": "9"},
                "contentDetails": {"duration": "PT8H"},
            }]})})()

    monkeypatch.setattr(channels, "resolve", lambda cid: {"main": "UC_TECH", "meditation": "UC_CALM"}.get(cid, cid))
    monkeypatch.setattr(channels, "is_connected", lambda cid: True)
    monkeypatch.setattr(channels, "youtube", lambda cid: _FakeYT())
    monkeypatch.setattr(web_growth, "_meditation_local_videos", lambda: [])

    recs = web_growth._fetch_channel_video_records_sync("UC_CALM", is_main=False, target_cid="UC_CALM")
    assert len(recs) == 1
    assert recs[0]["keyword"] == "8 Hours Heavy Rain on Window"
    assert recs[0]["views"] == 3200 and recs[0]["channel_id"] == "UC_CALM"


# ── Review Queue (multi-channel aggregation, filtering & routing) ─────────────

def test_review_queue_aggregates_and_filters_main_and_meditation_channels(tmp_path, monkeypatch):
    # Set up main OUTPUT_DIR with 1 held video
    main_out = tmp_path / "output_main"
    main_vid = main_out / "wordpress_speed_guide"
    main_vid.mkdir(parents=True)
    (main_vid / "video.mp4").write_bytes(b"v")
    (main_vid / "seo.json").write_text(json.dumps({"title": "WordPress Speed Guide"}), encoding="utf-8")
    (main_vid / "held_for_review.json").write_text(json.dumps({"quality_score": 55, "reasons": ["low hook"]}), encoding="utf-8")

    # Set up Meditation out_root with 1 held video
    med_out = tmp_path / "output_meditation"
    med_vid = med_out / "med_20261203_rain_sleep_90m"
    med_vid.mkdir(parents=True)
    (med_vid / "video.mp4").write_bytes(b"v")
    (med_vid / "thumbnail.jpg").write_bytes(b"j")
    (med_vid / "seo.json").write_text(json.dumps({"title": "Rain Sounds for Sleeping | 90 Minutes"}), encoding="utf-8")
    (med_vid / "manifest.json").write_text(json.dumps({"theme": "rain_sleep", "minutes": 90, "format_style": "ambient_room"}), encoding="utf-8")
    (med_vid / "held_for_review.json").write_text(json.dumps({"quality_score": None, "reasons": ["manual check"]}), encoding="utf-8")

    monkeypatch.setattr(web_review, "OUTPUT_DIR", main_out)
    monkeypatch.setattr(web_core, "OUTPUT_DIR", main_out)
    monkeypatch.setattr(ms, "SETTINGS_FILE", tmp_path / "meditation_settings.json")
    ms.save({"output_dir": str(med_out)})
    monkeypatch.setattr(channels, "resolve", lambda cid: {"main": "UC_TECH", "meditation": "UC_CALM"}.get(cid, cid))
    monkeypatch.setattr(channels, "channel_title", lambda cid: "SereneScape" if cid in ("meditation", "UC_CALM") else "Code Creativity Bd")

    # All channels returns BOTH videos with clear source + channel metadata
    q_all = json.loads(asyncio.run(web_review.review_queue(channel="all")).body)["queue"]
    assert {x["slug"] for x in q_all} == {"wordpress_speed_guide", "med_20261203_rain_sleep_90m"}
    med_item = next(x for x in q_all if x["slug"].startswith("med_"))
    assert med_item["source"] == "meditation" and med_item["channel_title"] == "SereneScape"
    assert med_item["thumbnail_url"] == "/output_meditation/med_20261203_rain_sleep_90m/thumbnail.jpg"

    # Filter to SereneScape only
    q_calm = json.loads(asyncio.run(web_review.review_queue(channel="UC_CALM")).body)["queue"]
    assert [x["slug"] for x in q_calm] == ["med_20261203_rain_sleep_90m"]

    # Filter to Code Creativity Bd only
    q_tech = json.loads(asyncio.run(web_review.review_queue(channel="UC_TECH")).body)["queue"]
    assert [x["slug"] for x in q_tech] == ["wordpress_speed_guide"]

    # Rejecting a meditation video from Review Queue writes rejected.json in Meditation out_root
    r_rej = asyncio.run(web_review.review_reject("med_20261203_rain_sleep_90m"))
    assert r_rej.status_code == 200 and (med_vid / "rejected.json").exists()
    q_after = json.loads(asyncio.run(web_review.review_queue(channel="UC_CALM")).body)["queue"]
    assert q_after == []
