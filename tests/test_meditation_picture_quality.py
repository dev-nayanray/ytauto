"""Phase 6 of the meditation quality overhaul: matched exposure, higher 4K bitrate, quality report."""
import json

from meditation import footage, pipeline, settings as ms


def test_4k_and_1080p_get_more_bitrate():
    s = ms.MeditationSettings(resolution="2160p")
    s.apply_resolution()
    assert s.effective_maxrate_mbps == 20.0
    s.resolution = "1080p"
    s.apply_resolution()
    assert s.effective_maxrate_mbps == 6.0
    assert pipeline.TYPICAL_MBPS["2160p"] == 20.0


def test_exposure_filter_brings_clips_toward_the_mood_target():
    assert footage.exposure_filter(30, "night") == "eq=gamma=1.250"      # too dark: lifted (capped)
    dark = footage.exposure_filter(45, "night")
    assert dark.startswith("eq=gamma=") and 1.0 < float(dark.split("=")[-1]) <= 1.25
    assert footage.exposure_filter(57, "night") == ""                  # already right: untouched
    assert float(footage.exposure_filter(80, "night").split("=")[-1]) < 1.0   # too bright: toned down
    assert footage.exposure_filter(None, "night") == "" and footage.exposure_filter(80, "day") == ""


def test_loop_filter_applies_exposure_before_the_grade():
    f = footage.loop_filter(30.0, 1920, 1080, 24, 2.5, grade="night_indigo", exposure="eq=gamma=1.100")
    assert "eq=gamma=1.100,eq=contrast" in f
    assert "eq=gamma" not in footage.loop_filter(30.0, 1920, 1080, 24, 2.5, grade="night_indigo")


def test_prepare_loop_measures_the_clip_only_when_grading(tmp_path, monkeypatch):
    calls, measured = [], []
    monkeypatch.setattr(footage, "probe_duration", lambda p: 40.0)
    monkeypatch.setattr(footage, "clip_frame", lambda p, share, w: measured.append(p) or None)
    import assemble
    monkeypatch.setattr(assemble, "_ffmpeg", lambda *a: calls.append(a))
    s = ms.MeditationSettings()
    footage.prepare_loop(tmp_path / "raw.mp4", tmp_path / "a.mp4", s, grade="night_indigo", mood="night")
    footage.prepare_loop(tmp_path / "raw.mp4", tmp_path / "b.mp4", s)
    assert len(measured) == 1 and len(calls) == 2
    cap = calls[0][calls[0].index("-maxrate") + 1]
    assert cap == f"{s.effective_maxrate_mbps * 1.4:.1f}M"


def test_quality_report_lists_every_clip_and_the_scores(tmp_path):
    d = tmp_path / "med_q"
    (d / "work" / "footage").mkdir(parents=True)
    (d / "work" / "footage" / "choices.json").write_text(json.dumps({
        "0": {"source": "pexels_video", "width": 3840, "height": 2160, "vision_score": 8.5,
              "page": "https://www.pexels.com/video/frozen-lake-at-dawn-1/"},
        "1": {"source": "pexels_video", "width": 2560, "height": 1440, "vision_score": 7.5, "query": "pines"},
        "_rejected": ["9"]}), encoding="utf-8")
    s = ms.MeditationSettings(resolution="2160p")
    s.apply_resolution()
    rep = pipeline.quality_report(d, s, {"review": {"score": 91}, "place": "Lofoten"}, {"seo_score": 100},
                                  {"file": "thumbnail_v2.jpg", "reason": "bold"})
    assert rep["summary"] == {"clips": 2, "native_resolution": 1, "parallax_3d": 0, "avg_vision_score": 8.0,
                              "target": "3840x2160", "bitrate_cap_mbps": 20.0}
    assert rep["clips"][0]["subject"] == "frozen lake at dawn" and rep["clips"][1]["subject"] == "pines"
    assert rep["script"] == {"score": 91} and rep["seo_score"] == 100 and rep["thumbnail"]["file"] == "thumbnail_v2.jpg"
    assert json.loads((d / "quality_report.json").read_text(encoding="utf-8"))["place"] == "Lofoten"
