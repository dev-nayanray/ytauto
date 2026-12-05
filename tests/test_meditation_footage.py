"""Real-footage visuals, resolution presets and the new thumbnail style."""
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from meditation import footage, settings as ms
from meditation.themes import THEMES


def test_resolution_presets_set_frame_size_and_quality():
    s = ms.MeditationSettings()
    for name, (w, h) in ms.RESOLUTIONS.items():
        s.resolution = name
        s.apply_resolution()
        assert (s.width, s.height) == (w, h) and not s.validate()
    s.resolution = "4K"
    s.apply_resolution()
    assert (s.resolution, s.width, s.height) == ("2160p", 3840, 2160)
    s.resolution = "2k"
    s.apply_resolution()
    assert s.resolution == "1440p" and s.video_crf <= 19
    s.resolution = "8k"
    assert any("resolution" in p for p in s.validate())


def test_footage_is_the_default_visual_mode():
    assert ms.MeditationSettings().visual_mode == "footage"


def test_pick_file_prefers_smallest_file_reaching_target():
    video = {"video_files": [
        {"file_type": "video/mp4", "width": 1280, "height": 720, "link": "a"},
        {"file_type": "video/mp4", "width": 1920, "height": 1080, "link": "b"},
        {"file_type": "video/mp4", "width": 3840, "height": 2160, "link": "c"},
        {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "portrait"},
    ]}
    assert footage.pick_file(video, 1920, 1080)["link"] == "b"
    assert footage.pick_file(video, 3840, 2160)["link"] == "c"
    low = {"video_files": [{"file_type": "video/mp4", "width": 960, "height": 540, "link": "x"}]}
    assert footage.pick_file(low, 1920, 1080) is None          # never upscale from low resolution


def test_search_skips_people_and_short_clips_and_ranks_matches(monkeypatch):
    def vid(i, url, dur=30, h=1080):
        return {"id": i, "url": url, "duration": dur, "user": {"name": "N"},
                "video_files": [{"file_type": "video/mp4", "width": h * 16 // 9, "height": h, "link": f"l{i}"}]}

    class R:
        ok, status_code = True, 200

        def json(self):
            return {"videos": [vid(1, "https://pexels.com/video/woman-by-window-1/"),
                               vid(2, "https://pexels.com/video/clouds-3/", dur=5),
                               vid(3, "https://pexels.com/video/sunny-field-4/"),
                               vid(4, "https://pexels.com/video/rain-drops-on-window-5/")]}

    class Sess:
        def get(self, *a, **k):
            return R()
    got = footage.search("rain on window", 1920, 1080, "key", Sess())
    assert [c["id"] for c in got] == [4, 3]
    assert got[0]["credit"].startswith("Video by N on Pexels")


def test_loop_filter_crossfades_end_into_start():
    f = footage.loop_filter(30.0, 1920, 1080, 24, 2.5)
    assert "xfade=transition=fade:duration=2.500:offset=25.000" in f
    assert "crop=1920:1080" in f and "trim=start=2.500" in f


def test_collect_footage_without_key_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(footage, "api_key", lambda: "")
    with pytest.raises(footage.FootageUnavailable):
        footage.collect_footage({"scenes": [{"scene": "aurora"}]}, {}, tmp_path, ms.MeditationSettings())


def test_scene_queries_put_claudes_query_first():
    qs = footage.scene_queries({"scene": "rain_window", "footage_query": "cozy cabin rain"},
                               {"image_queries": ["rain window", "rainy forest"]})
    assert qs[0] == "cozy cabin rain" and len(qs) == len({q.lower() for q in qs})


def test_clean_script_keeps_footage_query():
    from meditation import director
    data = {"scenes": [{"scene": "rain_window", "variant": "x", "minutes_on_screen": 3,
                        "footage_query": "rain on window night"},
                       {"scene": "aurora", "variant": "x", "minutes_on_screen": 2, "footage_query": ""}],
            "music": {}, "thumbnail_text": "RAIN & PIANO",
            "thumbnail_sub": "Rain Sounds + Piano for Relaxation", "chapters": []}
    plan = director.clean_script(data, {"theme": "rain_sleep"}, 60, ms.MeditationSettings())
    assert plan["scenes"][0]["footage_query"] == "rain on window night"
    assert plan["thumbnail_sub"] == "Rain Sounds + Piano for Relaxation"


def test_thumbnail_is_1280x720_and_text_is_white(tmp_path):
    from meditation import thumbnail
    src = tmp_path / "frame.jpg"
    Image.new("RGB", (1920, 1080), (60, 110, 80)).save(src)
    out = thumbnail.make_thumbnail([src], "Rain & Piano", "music for deep sleep", tmp_path / "t.jpg")
    img = Image.open(out).convert("RGB")
    assert img.size == (1280, 720)
    centre = img.crop((300, 250, 980, 400)).convert("L")
    assert max(centre.getdata()) > 230                         # big white title in the middle
    assert Path(out).stat().st_size < 2 * 1024 * 1024


def test_every_theme_has_its_own_footage_pool_and_scene_mapping():
    from meditation.director import THEME_SCENES
    from meditation.themes import THEMES
    pools = {k: set(v["footage"]) for k, v in THEMES.items()}
    assert all(len(p) >= 6 for p in pools.values())
    for a in pools:
        for b in pools:
            if a < b:
                assert len(pools[a] & pools[b]) <= 1, (a, b)      # visual worlds barely overlap
    assert set(THEME_SCENES) == set(THEMES)


def test_collect_footage_avoids_clips_used_by_earlier_videos(monkeypatch, tmp_path):
    monkeypatch.setattr(footage, "USED_FILE", tmp_path / "used.json")
    footage.remember_used([1, 2], ["old query"])
    monkeypatch.setattr(footage, "api_key", lambda: "k")
    monkeypatch.setattr(footage, "search", lambda q, w, h, key, sess=None: [
        {"id": i, "link": f"l{i}", "width": w, "height": h, "duration": 30, "credit": f"c{i}"} for i in (1, 2, 3, 4)])
    monkeypatch.setattr(footage, "download", lambda url, dest, sess=None: dest)
    monkeypatch.setattr(footage, "too_dark", lambda url, sess=None: False)
    monkeypatch.setattr(footage, "prepare_loop", lambda raw, loop, s: 20.0)
    monkeypatch.setattr(footage, "still", lambda clip, dest, at: dest)
    plan = {"scenes": [{"scene": "a", "seconds": 60}, {"scene": "b", "seconds": 60}]}
    from meditation.themes import THEMES
    got = footage.collect_footage(plan, THEMES["ocean_waves"], tmp_path / "w", ms.MeditationSettings(), seed="x")
    ids = {int(c[1:]) for c in got.credits}
    assert ids <= {3, 4} and len(ids) == 2                     # fresh clips, never the earlier 1/2
    assert set(footage.load_used()["ids"]) == {1, 2, 3, 4}


def test_pipeline_refuses_to_start_when_the_disk_is_too_small(monkeypatch, tmp_path):
    import meditation.pipeline as mp
    s = ms.MeditationSettings()
    s.output_dir = str(tmp_path / "out")
    s.resolution = "2160p"
    s.apply_resolution()
    monkeypatch.setattr(mp, "free_gb", lambda path: 2.8)
    monkeypatch.setattr(mp, "_notify", lambda text: None)
    r = mp.run_one(minutes=90, dry_run=True, s=s)
    assert r.state == "failed" and "Not enough disk space" in r.reasons[0] and "2160p" in r.reasons[0]


def test_final_disk_check_uses_the_real_loop_bitrate(monkeypatch, tmp_path):
    import meditation.pipeline as mp
    loop = tmp_path / "loop.mp4"
    loop.write_bytes(b"x" * 1_000_000)                      # 1 MB per 10 s loop = 100 kB/s
    music = tmp_path / "music.m4a"
    music.write_bytes(b"y" * 500_000)
    monkeypatch.setattr(mp.med_render, "probe", lambda p: {"duration": 10.0})
    need = mp.disk_needed_for_video(loop, music, 3600)
    assert abs(need - 0.3605) < 0.001                        # 360 MB video + 0.5 MB audio
    s = ms.MeditationSettings()
    monkeypatch.setattr(mp, "free_gb", lambda path: 0.5)
    with pytest.raises(mp.DiskFull, match="lower resolution"):
        mp.ensure_disk_space(tmp_path, need, s)


def test_intermediates_are_removed_once_the_loop_exists(tmp_path):
    import meditation.pipeline as mp
    (tmp_path / "cycle").mkdir()
    (tmp_path / "cycle" / "part_00.mp4").write_bytes(b"x")
    (tmp_path / "footage").mkdir()
    (tmp_path / "footage" / "00_raw_1.mp4").write_bytes(b"x")
    keep = tmp_path / "footage" / "00_loop_1920x1080.mp4"
    keep.write_bytes(b"x")
    mp._free_intermediates(tmp_path)
    assert not (tmp_path / "cycle").exists() and not (tmp_path / "footage" / "00_raw_1.mp4").exists()
    assert keep.exists()


def test_too_dark_detects_black_previews(monkeypatch):
    import io

    def png(color):
        b = io.BytesIO()
        Image.new("RGB", (64, 36), color).save(b, "PNG")
        return b.getvalue()

    class Sess:
        def __init__(self, data):
            self.data = data

        def get(self, url, timeout=0):
            return type("R", (), {"ok": True, "content": self.data})()
    assert footage.too_dark("u", Sess(png((4, 4, 6))))
    assert not footage.too_dark("u", Sess(png((90, 80, 70))))
    assert not footage.too_dark(None)


# ── clip count, strict no-reuse and the quality screen ──────────────────────────

THEME = THEMES["ocean_waves"]
PLAN3 = {"scenes": [{"scene": "a", "seconds": 60}, {"scene": "b", "seconds": 90}, {"scene": "c", "seconds": 30}]}


def _fake_footage(monkeypatch, tmp_path, search, download=None):
    """collect_footage without network or FFmpeg: *search* is the stand-in for footage.search."""
    monkeypatch.setattr(footage, "USED_FILE", tmp_path / "used.json")
    monkeypatch.setattr(footage, "api_key", lambda: "k")
    monkeypatch.setattr(footage, "search", search)
    monkeypatch.setattr(footage, "download", download or (lambda url, dest, sess=None: dest))
    monkeypatch.setattr(footage, "prepare_loop", lambda raw, loop, s: 30.0)
    monkeypatch.setattr(footage, "still", lambda clip, dest, at: dest)


def test_search_asks_for_the_requested_page_and_prefers_long_clips():
    seen = {}

    class R:
        ok, status_code = True, 200

        def json(self):
            return {"videos": []}

    class Sess:
        def get(self, url, headers=None, timeout=0, params=None):
            seen.update(params)
            return R()

    footage.search("calm lake", 1920, 1080, "key", Sess(), page=2)
    assert seen["page"] == 2 and seen["per_page"] >= 40


def test_clips_wanted_follows_the_setting_and_shots_keep_the_scene_order():
    s = ms.MeditationSettings()
    assert footage.clips_wanted(PLAN3, s) == 20                       # default setting, never fewer than 3 scenes
    s.scenic_clips_count = 9
    assert footage.clips_wanted(PLAN3, s) == 9
    s.scenic_clips_count = 0                                          # not a valid setting: the scenes as planned
    assert footage.clips_wanted(PLAN3, s) == 3
    assert footage._shots(PLAN3["scenes"], 8) == [                  # scene by scene; the first two get a third shot
        (0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)]


def test_collect_footage_uses_exactly_the_configured_number_of_clips(monkeypatch, tmp_path):
    calls = []

    def search(q, w, h, key, sess=None):
        first = 100 * (len(calls) + 1)
        calls.append(q)
        return [{"id": first + j, "link": f"l{first + j}", "width": w, "height": h, "duration": 30,
                 "credit": f"c{first + j}"} for j in range(6)]

    _fake_footage(monkeypatch, tmp_path, search)
    s = ms.MeditationSettings()
    s.scenic_clips_count = 9
    got = footage.collect_footage(PLAN3, THEME, tmp_path / "w", s, seed="x")
    ids = [int(c[1:]) for c in got.credits]
    assert len(ids) == len(set(ids)) == 9                             # exactly 9 different clips
    assert sum(seconds for _, seconds in got.clips) == pytest.approx(180.0)
    per_scene = [sum(seconds for _, seconds in got.clips[0:3]),          # scene by scene, in plan order
                 sum(seconds for _, seconds in got.clips[3:6]),
                 sum(seconds for _, seconds in got.clips[6:9])]
    assert per_scene == pytest.approx([60.0, 90.0, 30.0])              # every scene keeps its planned time
    assert set(footage.load_used()["ids"]) == set(ids)


def test_a_stock_clip_from_an_earlier_video_is_never_reused(monkeypatch, tmp_path):
    _fake_footage(monkeypatch, tmp_path, lambda q, w, h, key, sess=None: [
        {"id": i, "link": f"l{i}", "width": w, "height": h, "duration": 30, "credit": f"c{i}"} for i in (1, 2)])
    footage.remember_used([1, 2], ["old query"])
    with pytest.raises(footage.FootageUnavailable):                   # no fallback to the old clips
        footage.collect_footage(PLAN3, THEME, tmp_path / "w", ms.MeditationSettings(), seed="x")


def test_a_clip_that_is_dark_after_download_is_replaced_and_not_blacklisted(monkeypatch, tmp_path):
    asked = []

    def search(q, w, h, key, sess=None):
        return [{"id": 100 + j, "link": f"l{100 + j}", "width": w, "height": h, "duration": 30,
                 "credit": f"c{100 + j}"} for j in range(6)]

    def download(url, dest, sess=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")
        return dest

    def clip_problem(path, mood):
        asked.append(path.name)
        return "too dark (brightness 5, at least 24)" if len(asked) == 1 else ""

    _fake_footage(monkeypatch, tmp_path, search, download)
    monkeypatch.setattr(footage, "clip_problem", clip_problem)
    monkeypatch.setattr(footage, "clip_is_calm", lambda path: True)
    s = ms.MeditationSettings()
    s.scenic_clips_count = 4
    got = footage.collect_footage({"scenes": [{"scene": "a", "seconds": 60}]}, THEME, tmp_path / "w", s, seed="x")
    ids = {int(c[1:]) for c in got.credits}
    assert len(got.clips) == 4 and len(asked) == 5                     # the dark clip was replaced by a new one
    assert sum(seconds for _, seconds in got.clips) == pytest.approx(60.0)
    rejected_id = int(asked[0].split("_raw_")[1].split(".")[0])
    assert rejected_id not in ids
    cache = json.loads((tmp_path / "w" / "footage" / "choices.json").read_text(encoding="utf-8"))
    assert str(rejected_id) in cache["_rejected"]
    assert footage.load_used()["rejected"] == []                       # darkness is judged per video
    assert set(footage.load_used()["ids"]) == ids


def test_unusable_clips_are_remembered_for_every_video(monkeypatch, tmp_path):
    monkeypatch.setattr(footage, "USED_FILE", tmp_path / "used.json")
    footage.remember_used([3], ["q"], rejected=[9, 9, 8])
    footage.remember_used([4], ["r"], rejected=[7])
    used = footage.load_used()
    assert used["ids"] == [3, 4] and used["rejected"] == [9, 8, 7]


def test_picture_rules_reject_dark_murky_and_daytime_frames():
    import io
    from PIL import ImageDraw

    def png_bytes(img):
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    def sky(top, bottom, moon=None):
        """A vertical gradient (the sky) with an optional moon."""
        img = Image.new("RGB", (320, 180))
        px = img.load()
        for y in range(180):
            for x in range(320):
                px[x, y] = tuple(round(a + (b - a) * y / 179) for a, b in zip(top, bottom))
        if moon:
            ImageDraw.Draw(img).ellipse((200, 30, 260, 90), fill=moon)
        return img

    night = lambda img: footage.inspect_preview_bytes(png_bytes(img), mood="night")
    assert "too dark" in night(sky((10, 12, 18), (16, 16, 22)))[2]            # nearly black night clip
    assert "too bright" in night(sky((130, 130, 134), (100, 98, 96)))[2]     # as bright as daytime
    ok, score, reason = night(sky((48, 70, 125), (14, 20, 40), moon=(235, 232, 220)))
    assert ok, reason                                                        # a moonlit blue night picture
    ok, _, reason = footage.inspect_preview_bytes(png_bytes(Image.new("RGB", (320, 180), (150, 160, 175))),
                                                  mood="warm_indoor")
    assert not ok and "cold bright outdoor" in reason
    assert "too dark" in footage.inspect_preview_bytes(png_bytes(Image.new("RGB", (320, 180), (40, 40, 40))),
                                                       mood="day")[2]


def test_colour_grades_never_darken_a_clip():
    for name, chain in footage.COLOR_GRADES.items():
        assert "brightness=-" not in chain, name
        divisor = float(chain.rsplit("PI/", 1)[1])
        assert divisor >= 6.0, (name, "vignette too strong")
    assert "vignette=PI/6.5" in footage.grade_filter("night_indigo")
