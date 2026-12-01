"""Competitors / Intelligence / AI Engines are per channel."""
import asyncio
import json


class _Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


def _setup(monkeypatch, owners):
    import channel_settings
    import channels
    store = {"competitor_owner": dict(owners), "competitor_channel_ids": list(owners) + ["UC_OLD"]}
    monkeypatch.setattr(channel_settings, "get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(channel_settings, "load", lambda: dict(store))
    monkeypatch.setattr(channel_settings, "save", lambda d: store.update(d))
    monkeypatch.setattr(channels, "resolve", lambda r: {"main": "UC_TECH", "meditation": "UC_CALM"}.get(r, r))
    monkeypatch.setattr(channels, "known", lambda c: c in ("UC_TECH", "UC_CALM", "main", "meditation"))
    return store


def test_competitors_belong_to_one_of_my_channels(monkeypatch):
    import db
    import competitor
    from web import growth
    _setup(monkeypatch, {"UC_RAIN": "UC_CALM", "UC_DEV": "UC_TECH"})
    monkeypatch.setattr(db, "get_competitor_channels", lambda: [{"channel_id": c, "title": c} for c in
                                                               ("UC_RAIN", "UC_DEV", "UC_OLD")])
    monkeypatch.setattr(db, "get_top_competitor_videos", lambda limit=20, since_days=14: [
        {"channel_id": "UC_RAIN", "title": "Rain 10h"}, {"channel_id": "UC_DEV", "title": "React"},
        {"channel_id": "UC_OLD", "title": "Old"}])
    assert competitor.owner_of("UC_OLD") == "UC_TECH"              # legacy → main pipeline's channel
    med = json.loads(asyncio.run(growth.list_competitors(channel="UC_CALM")).body)
    main = json.loads(asyncio.run(growth.list_competitors(channel="main")).body)
    assert [c["channel_id"] for c in med["channels"]] == ["UC_RAIN"]
    assert {c["channel_id"] for c in main["channels"]} == {"UC_DEV", "UC_OLD"}
    assert [v["title"] for v in med["top_videos"]] == ["Rain 10h"]
    every = json.loads(asyncio.run(growth.list_competitors(channel="all")).body)
    assert len(every["channels"]) == 3


def test_move_competitor_to_another_channel(monkeypatch):
    from web import growth
    store = _setup(monkeypatch, {"UC_RAIN": "UC_TECH"})
    r = asyncio.run(growth.set_competitor_owner("UC_RAIN", _Req({"channel": "UC_CALM"})))
    assert r.status_code == 200 and store["competitor_owner"]["UC_RAIN"] == "UC_CALM"
    bad = asyncio.run(growth.set_competitor_owner("UC_RAIN", _Req({"channel": "UC_NOPE"})))
    assert bad.status_code == 400


def test_intelligence_for_a_non_main_channel(monkeypatch):
    import channels
    import growth_intelligence as gi
    import competitor
    _setup(monkeypatch, {})
    monkeypatch.setattr(channels, "channel_title", lambda c: "SereneScape")
    monkeypatch.setattr(channels, "roles_of", lambda c: ["meditation"])
    monkeypatch.setattr(channels, "profile_brief", lambda c: "Niche: sleep music")
    monkeypatch.setattr(channels, "youtube", lambda c: object())
    import web.youtube as wy
    monkeypatch.setattr(wy, "_channel_uploads", lambda yt, n: [
        {"title": "Fireplace", "views": 12, "likes": 1, "published": "2026-12-01T00", "is_short": False,
         "seo": {"score": 95}}])
    monkeypatch.setattr(competitor, "owner_of", lambda c: "UC_CALM")
    monkeypatch.setattr(gi.db, "get_top_competitor_videos", lambda limit=20, since_days=14: [
        {"channel_id": "UC_RAIN", "title": "Rain", "views_per_hour": 50.0, "views": 900}])
    d = gi.summary("UC_CALM")
    assert d["scope"] == "channel" and d["channel_title"] == "SereneScape"
    assert d["own_top_videos"][0]["title"] == "Fireplace" and d["exploding_competitors"][0]["title"] == "Rain"
    assert "sleep music" in d["identity"]


def test_engines_are_grouped_by_pipeline():
    import engine_registry
    d = engine_registry.get_all_engine_health()
    pipes = {e["pipeline"] for e in d["engines"].values()}
    assert {"main", "meditation", "all"} <= pipes
    assert d["engines"]["tutorial_planner"]["category"] == "Tutorial Studio"
    assert "pipelines" in d
