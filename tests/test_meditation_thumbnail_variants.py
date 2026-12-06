"""Phase 5 of the meditation quality overhaul: three thumbnail designs, the strongest one chosen."""
import json
import types
from pathlib import Path

from PIL import Image, ImageDraw

from meditation import settings as ms, thumbnail as mt


def _frame(path: Path, kind: int) -> Path:
    img = Image.new("RGB", (1280, 720))
    d = ImageDraw.Draw(img)
    for x in range(1280):
        v = int(x * 200 / 1279) + 20
        w = v if kind == 0 else 240 - v                       # kind 1 runs dark to the right
        d.line([(x, 0), (x, 719)], fill=(w, w // 2, 120))
    if kind == 2:
        for i in range(0, 1280, 160):
            d.rectangle([i, 0, i + 79, 719], fill=(200, 180, 60))
    img.save(path, "JPEG", quality=90)
    return path


def test_distinct_heroes_skips_look_alikes(tmp_path):
    a = _frame(tmp_path / "00_loop.jpg", 0)
    a2 = _frame(tmp_path / "01_loop.jpg", 0)
    b = _frame(tmp_path / "02_loop.jpg", 1)
    heroes = mt.distinct_heroes([a, a2, b], n=3)
    assert len(heroes) == 2 and b in heroes and not {a, a2} <= set(heroes)


def test_make_variants_writes_three_designs(tmp_path):
    frames = [_frame(tmp_path / f"{k:02d}_loop.jpg", k) for k in range(3)]
    vs = mt.make_variants(frames, "SNOWY CABIN", "Fall asleep fast", tmp_path, style="cozy_ambience",
                          mood="night", badge="4K • 3 HOURS")
    assert [v["path"].name for v in vs] == ["thumbnail_v1.jpg", "thumbnail_v2.jpg", "thumbnail_v3.jpg"]
    assert [v["style"] for v in vs] == ["cozy_ambience", "cozy_ambience", "deep_sleep"]
    assert vs[0]["cover"] != vs[1]["cover"]
    for v in vs:
        with Image.open(v["path"]) as im:
            assert im.size == (1280, 720)
        assert v["path"].stat().st_size < 2 * 1024 * 1024


def test_make_variants_without_pictures_still_makes_one(tmp_path):
    vs = mt.make_variants([], "DEEP SLEEP", "", tmp_path, style="deep_sleep")
    assert len(vs) == 1 and vs[0]["path"].exists()


def test_choose_variant_without_claude_keeps_the_house_style(tmp_path):
    s = ms.MeditationSettings()
    s.use_claude = False
    vs = [{"path": tmp_path / "a.jpg"}, {"path": tmp_path / "b.jpg"}]
    idx, why = mt.choose_variant(vs, "t", "night", s=s)
    assert idx == 0 and "house style" in why


def test_choose_variant_asks_vision_with_the_trend_references(tmp_path, monkeypatch):
    import anthropic
    import config
    frames = [_frame(tmp_path / f"{k}.jpg", k) for k in range(3)]
    vs = [{"path": f} for f in frames]
    sent = {}

    class Msgs:
        def create(self, **kw):
            sent.update(kw)
            text = types.SimpleNamespace(type="text", text=json.dumps({"best": 3, "scores": [6, 7, 9], "reason": "bold"}))
            return types.SimpleNamespace(content=[text], model="m",
                                         usage=types.SimpleNamespace(input_tokens=1, output_tokens=1))

    class Client:
        def __init__(self, api_key=None):
            self.beta = types.SimpleNamespace(messages=Msgs())

    monkeypatch.setattr(anthropic, "Anthropic", Client)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-test")
    s = ms.MeditationSettings()
    ref = (tmp_path / "0.jpg").read_bytes()
    idx, why = mt.choose_variant(vs, "Snowy Cabin | 3 Hours", "night", s=s, references=[ref, ref])
    assert idx == 2 and why == "bold"
    images = [c for c in sent["messages"][0]["content"] if c["type"] == "image"]
    assert len(images) == 5                                   # 2 trend references + 3 designs
    assert "most-viewed videos" in sent["messages"][0]["content"][-1]["text"]


def test_the_thumbnail_badge_never_claims_hdr():
    src = Path("meditation/pipeline.py").read_text(encoding="utf-8")
    assert "HDR\"" not in src and "4K HDR" not in src


def test_use_thumbnail_route_switches_the_design(tmp_path, monkeypatch):
    import pytest
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from web import meditation as wm
    d = tmp_path / "med_x"
    d.mkdir()
    _frame(d / "thumbnail_v1.jpg", 0)
    _frame(d / "thumbnail_v2.jpg", 1)
    _frame(d / "thumbnail.jpg", 0)
    monkeypatch.setattr(wm, "_safe_dir", lambda slug: d if slug == "med_x" else None)
    app = FastAPI()
    app.include_router(wm.router)
    c = TestClient(app)
    assert c.post("/api/meditation/med_x/use-thumbnail", json={"file": "../secret.jpg"}).status_code == 400
    r = c.post("/api/meditation/med_x/use-thumbnail", json={"file": "thumbnail_v2.jpg"})
    assert r.status_code == 200 and r.json()["ok"]
    assert (d / "thumbnail.jpg").read_bytes() == (d / "thumbnail_v2.jpg").read_bytes()
    assert json.loads((d / "manifest.json").read_text(encoding="utf-8"))["thumbnail_pick"]["file"] == "thumbnail_v2.jpg"
