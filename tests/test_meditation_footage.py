"""Real-footage visuals, resolution presets and the new thumbnail style."""
from pathlib import Path

import pytest
from PIL import Image

from meditation import footage, settings as ms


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
