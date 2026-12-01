"""Videos / Optimizer / Analytics / Shorts work for every connected channel, not only the main one."""
import asyncio
import json


def test_quick_seo_flags_real_problems():
    from web.youtube import _quick_seo
    good = _quick_seo("Rain Sounds for Sleep | 3 Hours Heavy Rain on a Cabin Roof",
                      "0:00 Start\n" + "Calm heavy rain for deep sleep. " * 12 + " #rain #sleep",
                      ["rain sounds", "sleep", "heavy rain", "rain on roof", "sleep music", "white noise"])
    bad = _quick_seo("Rain", "", [])
    assert good["score"] >= 90 and not good["issues"]
    assert bad["score"] < 50 and any("Title" in i for i in bad["issues"]) and any("tags" in i.lower() for i in bad["issues"])


def test_resolve_channel_maps_the_main_pipeline_channel(monkeypatch):
    import channels
    from web.youtube import _resolve_channel
    monkeypatch.setattr(channels, "resolve", lambda r: "UC_TECH" if r == "main" else None)
    assert _resolve_channel("main") == ("main", True)
    assert _resolve_channel("UC_TECH") == ("main", True)
    assert _resolve_channel("UC_CALM") == ("UC_CALM", False)


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


class _FakeYT:
    def channels(self):
        return type("C", (), {"list": lambda self, **k: _Exec({"items": [{"id": "UC_CALM", "contentDetails": {
            "relatedPlaylists": {"uploads": "UU_CALM"}}}]})})()

    def playlistItems(self):
        return type("P", (), {"list": lambda self, **k: _Exec({"items": [
            {"contentDetails": {"videoId": "vid0000000A"}}, {"contentDetails": {"videoId": "vid0000000B"}}]})})()

    def videos(self):
        items = [
            {"id": "vid0000000A", "snippet": {"title": "Fireplace for Sleep | 30 Minutes", "description": "Calm.",
                                               "publishedAt": "2026-12-01T10:00:00Z", "tags": ["fireplace"]},
             "statistics": {"viewCount": "12", "likeCount": "1"}, "contentDetails": {"duration": "PT30M"},
             "status": {"privacyStatus": "public"}},
            {"id": "vid0000000B", "snippet": {"title": "Rain #shorts", "description": "",
                                               "publishedAt": "2026-12-02T10:00:00Z"},
             "statistics": {"viewCount": "40"}, "contentDetails": {"duration": "PT45S"},
             "status": {"privacyStatus": "public"}},
        ]
        return type("V", (), {"list": lambda self, **k: _Exec({"items": items})})()


def test_per_video_list_comes_from_the_selected_channel(monkeypatch, tmp_path):
    import channels
    from web import youtube
    monkeypatch.setattr(channels, "resolve", lambda r: "UC_TECH" if r == "main" else None)
    monkeypatch.setattr(channels, "is_connected", lambda k: True)
    monkeypatch.setattr(channels, "youtube", lambda k: _FakeYT())
    monkeypatch.setattr(youtube, "_local_video_map", lambda k: {})
    r = asyncio.run(youtube.get_per_video_analytics(channel="UC_CALM"))
    vids = json.loads(r.body)["videos"]
    assert [v["id"] for v in vids] == ["vid0000000B", "vid0000000A"]        # sorted by views
    assert vids[0]["is_short"] and not vids[1]["is_short"]
    assert "seo" in vids[1] and vids[1]["seo"]["score"] < 100


def test_analytics_for_an_unconnected_channel_says_so(monkeypatch):
    import channels
    from web import youtube
    monkeypatch.setattr(channels, "resolve", lambda r: None)
    monkeypatch.setattr(channels, "is_connected", lambda k: False)
    r = asyncio.run(youtube.get_youtube_analytics(channel="UC_NOPE"))
    body = json.loads(r.body)
    assert body["connected"] is False and "Account page" in body["reason"]
