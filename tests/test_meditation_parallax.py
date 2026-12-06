"""3D parallax on real footage: seamless camera path, depth warping, still-camera check, safe fallbacks."""
import json
import subprocess

import numpy as np
import pytest

from meditation import parallax
from meditation.settings import MeditationSettings


def _settings(mode="all", **kw):
    s = MeditationSettings()
    s.parallax_3d = mode
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_camera_path_repeats_exactly_over_the_loop():
    n = 900
    assert parallax.camera(0, n, 1920, 1.0) == pytest.approx(parallax.camera(n, n, 1920, 1.0))
    dx, _, zoom = parallax.camera(n // 4, n, 1920, 1.0)
    assert dx == pytest.approx(parallax.SWAY * 1920) and zoom > 1
    assert parallax.camera(0, n, 1920, 1.0) == pytest.approx((0.0, 0.0, 1.0))


def test_depth_is_normalised_and_smooth():
    raw = np.tile(np.linspace(0, 50, 64, dtype=np.float32), (32, 1))
    d = parallax.normalize_depth(raw, 128, 64)
    assert d.shape == (64, 128) and d.min() >= 0 and d.max() <= 1 and d[:, -1].mean() > d[:, 0].mean()
    assert not parallax.normalize_depth(np.ones((8, 8)), 16, 8).any()        # flat input -> no depth


def test_near_things_move_more_than_far_things():
    h, w = 120, 200
    depth = np.zeros((h, w), np.float32)
    depth[:, w // 2:] = 1.0                                # right half near, left half far
    warp = parallax.Warper(depth, 1.0)
    mx0, _ = warp.maps(0.0, 0.0, 1.0)
    mx1, _ = warp.maps(10.0, 0.0, 1.0)
    shift = mx1 - mx0
    assert abs(shift[:, w - 20].mean()) > abs(shift[:, 20].mean()) + 5
    img = np.random.default_rng(1).integers(0, 255, (h, w, 3), dtype=np.uint8)
    out = warp.frame(img, 0, 100)
    assert out.shape == img.shape and out.dtype == np.uint8


def test_margin_keeps_the_move_inside_the_frame():
    w = 1920
    reach = parallax.SWAY * w * 2.0
    z = parallax.margin(w, 2.0)
    assert w / 2 * (1 - 1 / z) >= reach


def test_drift_finds_a_camera_pan():
    rng = np.random.default_rng(3)
    a = rng.random((90, 160)).astype(np.float32)
    import cv2
    a = cv2.GaussianBlur(a, (5, 5), 0)
    b = np.roll(a, 4, axis=1)
    assert parallax.drift(a, a) < 0.2
    assert parallax.drift(a, b) == pytest.approx(4, abs=0.5)


def test_off_does_nothing(tmp_path):
    loop = tmp_path / "00_loop.mp4"
    loop.write_bytes(b"x")
    assert parallax.apply(loop, _settings("off"), 30) is None
    assert not (tmp_path / "00_loop.3d.json").exists() and loop.read_bytes() == b"x"


def test_no_model_keeps_the_clip(tmp_path, monkeypatch):
    loop = tmp_path / "00_loop.mp4"
    loop.write_bytes(b"x")
    monkeypatch.setattr(parallax, "middle_frame", lambda p: np.zeros((40, 60, 3), np.uint8))
    monkeypatch.setattr(parallax, "depth_map", lambda f: None)
    assert parallax.apply(loop, _settings("all"), 30) is None
    assert loop.read_bytes() == b"x" and not (tmp_path / "00_loop.3d.json").exists()   # tried again next time


def test_moving_camera_is_skipped_in_auto_and_remembered(tmp_path, monkeypatch):
    loop = tmp_path / "00_loop.mp4"
    loop.write_bytes(b"x")
    monkeypatch.setattr(parallax, "still_camera", lambda p, length: False)
    info = parallax.apply(loop, _settings("auto"), 30)
    assert info == {"applied": False, "reason": "camera moves"}
    monkeypatch.setattr(parallax, "still_camera", lambda p, length: pytest.fail("must reuse the marker"))
    assert parallax.apply(loop, _settings("auto"), 30) == info
    assert parallax.applied_count(tmp_path) == 0


def test_flat_picture_is_skipped(tmp_path, monkeypatch):
    loop = tmp_path / "00_loop.mp4"
    loop.write_bytes(b"x")
    monkeypatch.setattr(parallax, "middle_frame", lambda p: np.zeros((40, 60, 3), np.uint8))
    monkeypatch.setattr(parallax, "depth_map", lambda f: np.full((40, 60), 0.5, np.float32))
    info = parallax.apply(loop, _settings("all"), 30)
    assert info["applied"] is False and "flat" in info["reason"]


def test_render_failure_keeps_the_original(tmp_path, monkeypatch):
    loop = tmp_path / "00_loop.mp4"
    loop.write_bytes(b"orig")
    depth = np.tile(np.linspace(0, 1, 60, dtype=np.float32), (40, 1))
    monkeypatch.setattr(parallax, "middle_frame", lambda p: np.zeros((40, 60, 3), np.uint8))
    monkeypatch.setattr(parallax, "depth_map", lambda f: depth)

    def boom(*a, **k):
        (tmp_path / "00_loop.3d.tmp.mp4").write_bytes(b"half")
        raise RuntimeError("encoder died")
    monkeypatch.setattr(parallax, "render", boom)
    assert parallax.apply(loop, _settings("all"), 30) is None
    assert loop.read_bytes() == b"orig" and not (tmp_path / "00_loop.3d.tmp.mp4").exists()


def test_a_stop_request_is_not_swallowed(tmp_path, monkeypatch):
    from meditation.pipeline import StopRequested
    loop = tmp_path / "00_loop.mp4"
    loop.write_bytes(b"orig")
    monkeypatch.setattr(parallax, "middle_frame", lambda p: np.zeros((40, 60, 3), np.uint8))
    monkeypatch.setattr(parallax, "depth_map", lambda f: np.tile(np.linspace(0, 1, 60, dtype=np.float32), (40, 1)))
    monkeypatch.setattr(parallax, "render", lambda *a, **k: (_ for _ in ()).throw(StopRequested("stop")))
    with pytest.raises(StopRequested):
        parallax.apply(loop, _settings("all"), 30)


def test_render_keeps_every_frame_and_the_size(tmp_path):
    from config import FFMPEG_EXE
    src = tmp_path / "00_loop.mp4"
    subprocess.run([FFMPEG_EXE, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=96x64:rate=30:duration=2",
                    "-pix_fmt", "yuv420p", str(src)], check=True)
    depth = np.tile(np.linspace(0, 1, 96, dtype=np.float32), (64, 1))
    out = tmp_path / "out.mp4"
    stops = []
    parallax.render(src, out, depth, _settings(fps=30), 1.0, check_stop=lambda: stops.append(1))
    assert parallax._probe(out) == parallax._probe(src) == (96, 64, 60)
    assert stops == []                                         # 60 frames < one check interval


def test_settings_validate_parallax():
    s = MeditationSettings()
    assert s.parallax_3d == "auto" and not [p for p in s.validate() if "parallax" in p]
    s.parallax_3d, s.parallax_strength, s.parallax_max_clips = "wild", 5.0, -1
    assert len([p for p in s.validate() if "parallax" in p]) == 3


def test_quality_report_counts_3d_clips(tmp_path):
    from meditation.pipeline import quality_report
    fdir = tmp_path / "work" / "footage"
    fdir.mkdir(parents=True)
    (fdir / "choices.json").write_text(json.dumps({
        "0": {"source": "pexels_video", "height": 2160, "parallax": True},
        "1": {"source": "pexels_video", "height": 2160}}))
    rep = quality_report(tmp_path, MeditationSettings(), None, None)
    assert rep["summary"]["parallax_3d"] == 1 and rep["clips"][0]["parallax_3d"] is True


def test_run_form_has_the_3d_switch_and_it_saves(tmp_path, monkeypatch):
    from pathlib import Path

    from meditation import settings as med_settings
    html = (Path(__file__).resolve().parent.parent / "templates" / "index.html").read_text(encoding="utf-8")
    assert "🧊 3D camera move" in html and "setParallax('all')" in html and "async setParallax(mode)" in html
    monkeypatch.setattr(med_settings, "SETTINGS_FILE", tmp_path / "meditation_settings.json")
    med_settings.save({"visual_mode": "footage"})
    s = med_settings.save({"parallax_3d": "all"})                 # what the button posts
    assert s.parallax_3d == "all" and s.visual_mode == "footage" and not s.validate()
