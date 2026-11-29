"""Meditation channel pipeline: settings, themes, images, audio, render plan, SEO, publish, dashboard routes."""
import asyncio
import json
import random
import sys
import types
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
from PIL import Image

from meditation import images as med_images
from meditation import music as med_music
from meditation import render as med_render
from meditation import seo as med_seo
from meditation import settings as med_settings
from meditation.themes import THEMES, pick_theme


@pytest.fixture
def s(tmp_path, monkeypatch):
    monkeypatch.setattr(med_settings, "SETTINGS_FILE", tmp_path / "meditation_settings.json")
    for k in list(__import__("os").environ):
        if k.startswith("MEDITATION_"):
            monkeypatch.delenv(k)
    st = med_settings.MeditationSettings()
    st.output_dir = str(tmp_path / "out")
    st.music_dir = str(tmp_path / "music")
    st.token_file = str(tmp_path / "token_meditation.json")
    return st


# ── settings ────────────────────────────────────────────────────────────────────

def test_defaults_are_30_to_60_minutes_and_valid(s):
    assert (s.min_minutes, s.max_minutes) == (30, 60)
    assert s.validate() == []
    assert s.clamp_minutes(5) == 30 and s.clamp_minutes(90) == 60 and s.clamp_minutes(45) == 45
    assert s.clamp_minutes(None) == s.target_minutes


def test_validate_catches_bad_values(s):
    s.max_minutes, s.motion, s.fade_seconds = 10, "spin", 60
    problems = " ".join(s.validate())
    assert "max_minutes" in problems and "motion" in problems and "fade_seconds" in problems


def test_save_and_load_roundtrip_ignores_unknown_keys(s, monkeypatch):
    out = med_settings.save({"target_minutes": "45", "binaural": "false", "evil": 1, "themes": "rain_sleep, ocean_waves"})
    assert out.target_minutes == 45 and out.binaural is False and out.themes == ["rain_sleep", "ocean_waves"]
    assert "evil" not in json.loads(med_settings.SETTINGS_FILE.read_text())
    monkeypatch.setenv("MEDITATION_TARGET_MINUTES", "50")
    assert med_settings.load().target_minutes == 50          # env overrides file


# ── themes ──────────────────────────────────────────────────────────────────────

def test_every_theme_has_required_fields():
    need = {"label", "purpose", "title_hooks", "image_queries", "ai_prompt", "base_hz", "chord", "textures", "palette"}
    for key, th in THEMES.items():
        assert need <= set(th), key
        assert th["image_queries"] and th["title_hooks"] and len(th["palette"]) >= 2


def test_pick_theme_named_unknown_and_rotation():
    assert pick_theme("rain_sleep")[0] == "rain_sleep"
    with pytest.raises(ValueError):
        pick_theme("nope")
    recent = ["deep_sleep", "rain_sleep"]
    for i in range(30):
        key, _ = pick_theme(allowed=["deep_sleep", "rain_sleep", "ocean_waves"], recent=recent, rng=random.Random(i))
        assert key == "ocean_waves"


# ── images ──────────────────────────────────────────────────────────────────────

def test_generated_art_is_landscape_and_not_black():
    img = med_images.generate_art(THEMES["deep_sleep"]["palette"], seed=3, width=480, height=270)
    assert img.size == (480, 270)
    assert np.asarray(img.convert("L")).mean() > 6


def test_normalise_crops_to_exact_size_with_zoom_margin(tmp_path):
    raw = Image.new("RGB", (1000, 1000), (40, 80, 120))
    out = med_images.normalise(raw, tmp_path / "a.jpg", 320, 180)
    w, h = Image.open(out).size
    assert (w, h) == (round(320 * 1.12), round(180 * 1.12)) or (w, h) == (int(320 * 1.12), int(180 * 1.12))


def test_collect_images_falls_back_to_generated_without_keys(s, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("STABILITY_API_KEY", raising=False)
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    s.width, s.height, s.max_unique_images = 320, 180, 4
    res = med_images.collect_images(THEMES["ocean_waves"], 10, tmp_path / "imgs", s, "med_test")
    assert 1 <= len(res.paths) <= 4 and set(res.sources) == {"generated"} and res.credits == []
    assert all(p.exists() for p in res.paths)


def test_ai_failures_switch_to_next_source(s, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    s.width, s.height, s.max_unique_images, s.image_source = 320, 180, 3, "auto"
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("api down")
    monkeypatch.setattr(med_images, "generate_ai_image", boom)
    res = med_images.collect_images(THEMES["deep_sleep"], 3, tmp_path / "imgs", s, "med_t2")
    assert len(calls) <= 3 and len(res.paths) == 3 and set(res.sources) == {"generated"}


# ── audio ───────────────────────────────────────────────────────────────────────

def test_ambient_loop_is_seamless_stereo_and_binaural(tmp_path):
    th = THEMES["deep_sleep"]
    p = med_music.generate_ambient_loop(th, tmp_path / "loop.wav", loop_s=20, seed=1, binaural=True)
    with wave.open(str(p)) as w:
        assert w.getnchannels() == 2 and w.getsampwidth() == 2
        sr, frames = w.getframerate(), w.readframes(w.getnframes())
    a = np.frombuffer(frames, dtype=np.int16).reshape(-1, 2).astype(float)
    assert abs(len(a) / sr - 20) < 0.05
    assert np.abs(a).max() > 1000                       # audible
    assert not np.allclose(a[:, 0], a[:, 1])            # binaural → channels differ
    # seam: the jump end→start is no bigger than typical sample-to-sample change
    step = np.abs(np.diff(a[:, 0])).mean()
    assert abs(a[-1, 0] - a[0, 0]) < step * 20 + 50


def test_playlist_covers_duration_and_skips_tiny_tracks(tmp_path, monkeypatch):
    tracks = [tmp_path / f"t{i}.mp3" for i in range(3)]
    lens = {tracks[0]: 200.0, tracks[1]: 300.0, tracks[2]: 4.0}
    monkeypatch.setattr(med_music, "_probe_duration", lambda t: lens[t])
    pl = med_music._playlist(tracks, 1800, "seed", xfade=6)
    assert tracks[2] not in [t for t, _ in pl]
    assert sum(d - 6 for _, d in pl) >= 1800


# ── render plan / checks ────────────────────────────────────────────────────────

def test_plan_segments_covers_exact_duration_and_merges_short_tail(tmp_path):
    imgs = [tmp_path / f"{i}.jpg" for i in range(4)]
    segs = med_render.plan_segments(imgs, 3600, 90, "slow_zoom", 3)
    assert abs(sum(x.duration_s for x in segs) - 3600) < 1e-6 and len(segs) == 40
    segs = med_render.plan_segments(imgs, 3602, 90, "slow_zoom", 3)    # 2 s tail → merged
    assert len(segs) == 41 - 1 and segs[-1].duration_s == 92
    assert {x.motion for x in segs} == {"zoom_in", "zoom_out"}
    assert {x.motion for x in med_render.plan_segments(imgs, 600, 90, "static", 3)} == {"static"}
    with pytest.raises(ValueError):
        med_render.plan_segments([], 60, 30)


def test_check_video_flags_wrong_length_silence_and_resolution(s, tmp_path, monkeypatch):
    img = tmp_path / "ok.jpg"
    Image.new("RGB", (64, 36), (90, 90, 90)).save(img)
    monkeypatch.setattr(med_render, "probe", lambda p: {"duration": 600.0, "width": 1280, "height": 720, "has_audio": True})
    monkeypatch.setattr(med_render, "mean_volume_db", lambda p, at, length_s=30.0: -70.0)
    ok, reasons = med_render.check_video(tmp_path / "v.mp4", 3600, s, [img])
    text = " ".join(reasons)
    assert not ok and "differs" in text and "outside" in text and "resolution" in text and "silent" in text


# ── SEO ─────────────────────────────────────────────────────────────────────────

def test_metadata_has_length_credits_disclaimer_and_passes_policy(s):
    import content_policy
    meta = med_seo.build_metadata(THEMES["rain_sleep"], 60, s, "med_x", ["Photo by A on Pexels"], ["calm_piano-1.mp3"],
                                  use_llm=False)
    assert "1 Hour" in meta["title"] and len(meta["title"]) <= 100
    assert "Pexels" in meta["description"] and "calm piano 1" in meta["description"]
    assert content_policy.check_text(meta["title"] + "\n" + meta["description"]).ok
    assert med_seo.length_label(30) == "30 Minutes" or "30" in med_seo.length_label(30)


def test_llm_text_with_medical_claim_is_rejected(s, monkeypatch):
    monkeypatch.setattr(med_seo, "_llm_rewrite", lambda *a, **k: {
        "title": "1 Hour Meditation That Cures Anxiety Disorder", "description": "Cures depression and insomnia.",
        "tags": ["x"]})
    meta = med_seo.build_metadata(THEMES["anxiety_relief"], 60, s, "med_y", [], [], use_llm=True)
    assert "Cures" not in meta["title"]


# ── publish ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def fake_gapi(monkeypatch):
    http = types.ModuleType("googleapiclient.http")
    http.MediaFileUpload = mock.MagicMock()
    pkg = types.ModuleType("googleapiclient")
    pkg.http = http
    monkeypatch.setitem(sys.modules, "googleapiclient", pkg)
    monkeypatch.setitem(sys.modules, "googleapiclient.http", http)


def _video_dir(s, slug="med_20261129_rain_sleep_60m"):
    d = s.out_root / slug
    d.mkdir(parents=True)
    (d / "video.mp4").write_bytes(b"\0" * 1024)
    (d / "thumbnail.jpg").write_bytes(b"\0")
    return d


def test_upload_blocked_without_meditation_token(s, fake_gapi):
    import upload
    d = _video_dir(s)
    with pytest.raises(upload.PublishBlocked, match="not connected"):
        from meditation.publish import upload_meditation
        upload_meditation(d / "video.mp4", d / "thumbnail.jpg", {"title": "t", "description": "d"}, d, s)


def test_upload_uses_own_token_category_and_daily_cap(s, fake_gapi, monkeypatch):
    import upload
    from meditation.publish import upload_meditation
    Path(s.token_file).write_text("{}")
    used_tokens, bodies = [], []
    yt = mock.MagicMock()
    monkeypatch.setattr(upload, "get_youtube_service", lambda token_file=None: used_tokens.append(token_file) or yt)
    monkeypatch.setattr(upload, "_execute_resumable", lambda req: "VIDmed1")
    monkeypatch.setattr(upload, "_set_thumbnail", lambda *a: None)
    yt.videos().insert.side_effect = lambda **kw: bodies.append(kw["body"]) or mock.MagicMock()

    d1 = _video_dir(s, "med_a")
    pref = datetime.now(timezone.utc) + timedelta(hours=3)
    vid = upload_meditation(d1 / "video.mp4", d1 / "thumbnail.jpg", {"title": "Rain 1 Hour", "description": "x"},
                            d1, s, preferred=pref)
    assert vid == "VIDmed1" and used_tokens == [s.token_path]
    assert bodies[0]["snippet"]["categoryId"] == "10" and bodies[0]["snippet"]["defaultAudioLanguage"] == "zxx"
    # Sentinel makes it idempotent
    assert upload_meditation(d1 / "video.mp4", d1 / "thumbnail.jpg", {}, d1, s) == "VIDmed1"

    d2 = _video_dir(s, "med_b")
    upload_meditation(d2 / "video.mp4", d2 / "thumbnail.jpg", {"title": "Ocean 1 Hour", "description": "x"},
                      d2, s, preferred=pref)
    day1 = datetime.fromisoformat((d1 / "publish_at.txt").read_text()).date()
    day2 = datetime.fromisoformat((d2 / "publish_at.txt").read_text()).date()
    assert day2 > day1                                    # 1/day cap on the meditation channel's own slots


def test_held_video_is_not_uploaded_until_approved(s, fake_gapi, monkeypatch):
    import upload
    from meditation.publish import upload_meditation
    Path(s.token_file).write_text("{}")
    d = _video_dir(s)
    (d / "held_for_review.json").write_text(json.dumps({"reasons": ["x"]}))
    monkeypatch.setattr(upload, "get_youtube_service", lambda token_file=None: pytest.fail("must not reach YouTube"))
    with pytest.raises(upload.PublishBlocked):
        upload_meditation(d / "video.mp4", d / "thumbnail.jpg", {"title": "t", "description": "d"}, d, s)


# ── dashboard routes ────────────────────────────────────────────────────────────

def test_reject_route_refuses_path_traversal(s, monkeypatch):
    pytest.importorskip("fastapi")
    from web import meditation as wm
    monkeypatch.setattr(wm, "_s", lambda: s)
    assert wm._safe_dir("../etc") is None and wm._safe_dir("med_../../x") is None and wm._safe_dir("abc") is None
    d = _video_dir(s, "med_ok")
    assert wm._safe_dir("med_ok") == d.resolve()
    r = asyncio.run(wm.meditation_reject("med_ok"))
    payload = json.loads(r.body) if hasattr(r, "body") else r.args[0]
    assert payload["ok"] and (d / "rejected.json").exists()


# ── end to end (real FFmpeg, tiny & short) ──────────────────────────────────────

@pytest.mark.e2e
def test_e2e_meditation_dry_run_renders_a_checked_video(s, monkeypatch):
    import shutil
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    import state_store
    from meditation import pipeline
    for k in ("OPENAI_API_KEY", "STABILITY_API_KEY", "PEXELS_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(pipeline, "_notify", lambda t: None)
    monkeypatch.setattr(med_seo, "_llm_rewrite", lambda *a, **k: None)
    monkeypatch.setattr(state_store, "save", lambda *a, **k: None)
    s.min_minutes, s.max_minutes, s.target_minutes = 1, 2, 1
    s.width, s.height, s.fps, s.seconds_per_image, s.fade_seconds = 320, 180, 12, 20, 2
    s.max_unique_images, s.preset = 3, "ultrafast"
    res = pipeline.run_one(theme="ocean_waves", minutes=1, dry_run=True, s=s)
    assert res.state == "gate_passed", res.reasons
    info = med_render.probe(res.out_dir / "video.mp4")
    assert abs(info["duration"] - 60) <= 3 and (info["width"], info["height"]) == (320, 180) and info["has_audio"]
    for f in ("seo.json", "manifest.json", "thumbnail.jpg"):
        assert (res.out_dir / f).exists()
    assert not (res.out_dir / "work" / "segments").exists()
