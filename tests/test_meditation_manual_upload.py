"""Manual upload kit (YouTube locks API uploads of unverified projects to private) + dark-scene rule."""
import asyncio
import json

from PIL import Image


class _Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


def _video(tmp_path):
    d = tmp_path / "med_x"
    d.mkdir()
    (d / "video.mp4").write_bytes(b"x" * 1000)
    (d / "thumbnail.jpg").write_bytes(b"j")
    (d / "seo.json").write_text(json.dumps({"title": "Rain Sounds <for> Sleep", "description": "Calm rain.",
                                            "tags": ["rain sounds", "sleep music"]}), encoding="utf-8")
    (d / "held_for_review.json").write_text("{}")
    return d


def test_upload_kit_has_clean_metadata_and_studio_link(monkeypatch, tmp_path):
    from web import meditation as wm
    import channels
    d = _video(tmp_path)
    monkeypatch.setattr(wm, "_safe_dir", lambda slug: d)
    monkeypatch.setattr(channels, "resolve", lambda r: "UC_CALM")
    monkeypatch.setattr(channels, "channel_title", lambda r: "SereneScape")
    r = asyncio.run(wm.meditation_upload_kit("med_x"))
    kit = json.loads(r.body)
    assert r.status_code == 200 and "<" not in kit["title"] and kit["tags"] == "rain sounds, sleep music"
    assert kit["channel"] == "SereneScape" and "UC_CALM/videos/upload" in kit["upload_url"]
    assert kit["thumbnail_url"].endswith("/med_x/thumbnail.jpg") and not kit["uploaded"]


def test_mark_uploaded_records_the_link_and_releases_the_hold(monkeypatch, tmp_path):
    from web import meditation as wm
    d = _video(tmp_path)
    monkeypatch.setattr(wm, "_safe_dir", lambda slug: d)

    async def _nob(msg):
        return None
    monkeypatch.setattr(wm._core, "_broadcast", _nob)
    bad = asyncio.run(wm.meditation_mark_uploaded("med_x", _Req({"url": "not a link"})))
    assert bad.status_code == 400 and not (d / "uploaded.txt").exists()
    ok = asyncio.run(wm.meditation_mark_uploaded("med_x", _Req({"url": "https://youtu.be/AbCdEfGhIjK"})))
    assert ok.status_code == 200 and (d / "uploaded.txt").read_text() == "AbCdEfGhIjK"
    assert not (d / "held_for_review.json").exists() and (d / "approved_for_review.json").exists()


def test_one_dark_night_scene_does_not_hold_the_video(monkeypatch, tmp_path):
    from meditation import render, settings as ms
    imgs = []
    for i, c in enumerate([(2, 2, 2), (90, 90, 90), (120, 100, 80), (60, 70, 90)]):
        p = tmp_path / f"{i}.jpg"
        Image.new("RGB", (64, 36), c).save(p)
        imgs.append(p)
    s = ms.MeditationSettings()
    monkeypatch.setattr(render, "probe", lambda p: {"duration": 1800.0, "width": s.width, "height": s.height,
                                                    "has_audio": True})
    monkeypatch.setattr(render, "mean_volume_db", lambda *a, **k: -25.0)
    ok, reasons = render.check_video(tmp_path / "v.mp4", 1800.0, s, imgs)
    assert ok, reasons
    ok, reasons = render.check_video(tmp_path / "v.mp4", 1800.0, s, imgs[:1] * 3 + imgs[1:2])
    assert not ok and "3 of 4" in reasons[0]
