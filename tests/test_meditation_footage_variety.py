"""Phase 2 of the meditation quality overhaul: one distinct shot per clip, no look-alike footage,
full-resolution clips first and no people/cars in stock footage."""
import io

import pytest
from PIL import Image, ImageDraw

from meditation import director, footage, settings as ms
from meditation.themes import THEMES

THEME = THEMES["ocean_waves"]


def _png(kind: int) -> bytes:
    """Distinct test pictures: kind 0 a left-to-right gradient, 1 its mirror, 2 a checkerboard."""
    img = Image.new("L", (160, 90))
    d = ImageDraw.Draw(img)
    for x in range(160):
        v = int(x * 255 / 159)
        d.line([(x, 0), (x, 89)], fill=v if kind == 0 else 255 - v)
    if kind == 2:
        for i in range(0, 160, 20):
            for j in range(0, 90, 15):
                d.rectangle([i, j, i + 9, j + 7], fill=255 if (i // 20 + j // 15) % 2 else 0)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def test_bad_words_are_matched_as_whole_words():
    assert footage._looks_unsuitable({"url": "https://www.pexels.com/video/cars-on-street-in-winter-10692235/"})
    assert footage._looks_unsuitable({"tags": "people, beach, sunset"})
    assert footage._looks_unsuitable({"url": "https://pexels.com/video/a-city-street-at-night-3/"})
    assert not footage._looks_unsuitable({"url": "https://pexels.com/video/romantic-mansion-garden-in-rain-3/"})
    assert not footage._looks_unsuitable({"url": "https://pexels.com/video/manta-reef-and-german-alps-9/"})


def test_preview_hash_tells_same_and_different_pictures_apart():
    a, a2, b = footage.preview_hash(_png(0)), footage.preview_hash(_png(0)), footage.preview_hash(_png(1))
    assert a is not None and a == a2
    assert footage.looks_like(a, [a2]) and not footage.looks_like(a, [b])
    assert not footage.looks_like(None, [a]) and footage.preview_hash(b"not a picture") is None


def test_fingerprints_are_remembered_with_the_used_clips(monkeypatch, tmp_path):
    monkeypatch.setattr(footage, "USED_FILE", tmp_path / "used.json")
    footage.remember_used([1], ["q"], hashes=[11, None])
    footage.remember_used([2], ["r"], hashes=[11, 12])
    assert footage.load_used()["hashes"] == [11, 12]


def _fake(monkeypatch, tmp_path, cands, images):
    monkeypatch.setattr(footage, "USED_FILE", tmp_path / "used.json")
    monkeypatch.setattr(footage, "api_key", lambda: "k")
    monkeypatch.setattr(footage, "pixabay_api_key", lambda: "")
    monkeypatch.setattr(footage, "search", lambda q, w, h, key, sess=None: [dict(c) for c in cands])
    monkeypatch.setattr(footage, "download", lambda url, dest, sess=None: dest)
    monkeypatch.setattr(footage, "prepare_loop", lambda raw, loop, s: 30.0)
    monkeypatch.setattr(footage, "still", lambda clip, dest, at: dest)
    monkeypatch.setattr(footage, "save_hero_frame", lambda *a, **k: False)
    monkeypatch.setattr(footage, "evaluate_candidate", lambda c, q, th, s=None, session=None: (True, 8.0, "ok"))
    monkeypatch.setattr(footage, "_fetch_preview_bytes", lambda url, session=None: images.get(url))


def _cand(i, img, h=1080):
    return {"id": i, "link": f"l{i}", "width": h * 16 // 9, "height": h, "duration": 30, "credit": f"c{i}",
            "image": img}


def test_a_clip_that_looks_like_one_from_an_earlier_video_is_skipped(monkeypatch, tmp_path):
    images = {"same": _png(0), "other": _png(1), "third": _png(2)}
    _fake(monkeypatch, tmp_path, [_cand(1, "same"), _cand(2, "other"), _cand(3, "third")], images)
    footage.remember_used([99], ["old"], hashes=[footage.preview_hash(images["same"])])
    s = ms.MeditationSettings()
    s.scenic_clips_count = 4
    got = footage.collect_footage({"scenes": [{"scene": "a", "seconds": 60}]}, THEME, tmp_path / "w", s, seed="x")
    ids = {int(c[1:]) for c in got.credits}
    assert 1 not in ids and ids <= {2, 3}                 # the look-alike of the old clip is never used
    assert footage.preview_hash(images["other"]) in footage.load_used()["hashes"]


def test_two_look_alike_clips_never_appear_in_one_video(monkeypatch, tmp_path):
    images = {"a": _png(0), "a_again": _png(0), "b": _png(1)}
    _fake(monkeypatch, tmp_path, [_cand(1, "a"), _cand(2, "a_again"), _cand(3, "b")], images)
    s = ms.MeditationSettings()
    s.scenic_clips_count = 4
    got = footage.collect_footage({"scenes": [{"scene": "a", "seconds": 60}]}, THEME, tmp_path / "w", s, seed="x")
    ids = {int(c[1:]) for c in got.credits}
    assert not {1, 2} <= ids and 3 in ids


def test_full_resolution_clips_are_chosen_before_upscaled_ones(monkeypatch, tmp_path):
    images = {"x": _png(0), "y": _png(1)}
    _fake(monkeypatch, tmp_path, [_cand(1, "x", h=1440), _cand(2, "y", h=2160)], images)
    s = ms.MeditationSettings()
    s.resolution = "2160p"
    s.apply_resolution()
    s.scenic_clips_count = 4
    got = footage.collect_footage({"scenes": [{"scene": "a", "seconds": 60}]}, THEME, tmp_path / "w", s, seed="x")
    assert got.credits[0] == "c2"


@pytest.mark.parametrize("fmt,clips,expected", [
    ("deep_sleep_music", 20, 20), ("scenic_film", 40, 40), ("scenic_film", 2, 4), ("deep_sleep_music", 99, 40),
    ("ambient_room", 20, 2), ("quran_recitation", 20, 5)])
def test_the_script_plans_one_shot_per_clip(fmt, clips, expected):
    s = ms.MeditationSettings()
    s.scenic_clips_count = clips
    assert director.shot_count(fmt, s) == expected


def test_deep_sleep_script_keeps_all_the_shots_it_was_asked_for():
    s = ms.MeditationSettings()
    s.scenic_clips_count = 12
    data = {"scenes": [{"scene": "moonlit_lake", "variant": "x", "minutes_on_screen": 2, "shot": f"shot {i}",
                        "footage_query": f"q {i}"} for i in range(12)],
            "music": {}, "chapters": []}
    plan = director.clean_script(data, {"theme": "deep_sleep"}, 90, s)
    assert len(plan["scenes"]) == 12
    local = director.local_script({"theme": "deep_sleep"}, 90, s, "seed")
    assert len(local["scenes"]) >= 4


def test_ambient_room_downloads_only_the_one_clip_it_shows():
    s = ms.MeditationSettings()
    assert footage.clips_wanted({"format_style": "ambient_room", "scenes": [{}, {}]}, s) == 1
    assert footage.clips_wanted({"format_style": "scenic_film", "scenes": [{}, {}]}, s) == 20
