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

def test_defaults_are_30_to_180_minutes_real_footage_and_valid(s):
    assert (s.min_minutes, s.max_minutes, s.target_minutes) == (30, 180, 90)
    assert s.visual_mode == "footage" and s.resolution == "1080p" and s.use_claude and s.claude_model == "claude-opus-5-5"
    assert s.validate() == []
    assert s.clamp_minutes(5) == 30 and s.clamp_minutes(300) == 180 and s.clamp_minutes(45) == 45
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
    import channels                      # the fake client is not a real channel: skip the channel check
    monkeypatch.setattr(channels, "verify_login", lambda role, yt: (True, "ok"))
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
    used_scopes = []
    monkeypatch.setattr(upload, "get_youtube_service",
                        lambda token_file=None, scopes=None: used_scopes.append(scopes) or used_tokens.append(token_file) or yt)
    monkeypatch.setattr(upload, "_execute_resumable", lambda req: "VIDmed1")
    monkeypatch.setattr(upload, "_set_thumbnail", lambda *a: None)
    yt.videos().insert.side_effect = lambda **kw: bodies.append(kw["body"]) or mock.MagicMock()

    d1 = _video_dir(s, "med_a")
    pref = datetime.now(timezone.utc) + timedelta(hours=3)
    vid = upload_meditation(d1 / "video.mp4", d1 / "thumbnail.jpg", {"title": "Rain 1 Hour", "description": "x"},
                            d1, s, preferred=pref)
    assert vid == "VIDmed1" and used_tokens == [s.token_path]
    assert used_scopes == [upload.MEDITATION_SCOPES]          # YouTube-only: never Drive/Analytics
    # An instrumental track sends no audio language: YouTube rejects the "zxx" it serves itself.
    assert bodies[0]["snippet"]["categoryId"] == "10" and "defaultAudioLanguage" not in bodies[0]["snippet"]
    # Sentinel makes it idempotent
    assert upload_meditation(d1 / "video.mp4", d1 / "thumbnail.jpg", {}, d1, s) == "VIDmed1"

    d2 = _video_dir(s, "med_b")
    upload_meditation(d2 / "video.mp4", d2 / "thumbnail.jpg", {"title": "Ocean 1 Hour", "description": "x"},
                      d2, s, preferred=pref)
    day1 = datetime.fromisoformat((d1 / "publish_at.txt").read_text()).date()
    day2 = datetime.fromisoformat((d2 / "publish_at.txt").read_text()).date()
    assert day2 > day1                                    # 1/day cap on the meditation channel's own slots


def test_upload_retries_with_plain_metadata_when_youtube_rejects_fields(s, fake_gapi, monkeypatch):
    """YouTube refuses values it cannot store (INVALID_REQUEST_METADATA): retry with the text fields only."""
    import upload
    from meditation.publish import upload_meditation
    Path(s.token_file).write_text("{}")
    bodies, bodies_seen_by_uploader = [], []
    yt = mock.MagicMock()

    class Rejected(Exception):
        pass

    def execute(req):
        if not bodies_seen_by_uploader:       # the first attempt is refused at once, before any byte is sent
            bodies_seen_by_uploader.append(req)
            raise Rejected('HttpError 400 returned "Request contains an invalid argument." '
                           "[{'domain': 'youtube.api.v3.VideoInsertResponse.Error', "
                           "'reason': 'INVALID_REQUEST_METADATA'}]")
        return "VIDok"

    monkeypatch.setattr(upload, "get_youtube_service", lambda token_file=None, scopes=None: yt)
    monkeypatch.setattr(upload, "_execute_resumable", execute)
    monkeypatch.setattr(upload, "_set_thumbnail", lambda *a: None)
    yt.videos().insert.side_effect = lambda **kw: bodies.append(kw["body"]) or mock.MagicMock()
    d = _video_dir(s, "med_retry")
    s.quran_channel_guard = False                       # the test channel is a general meditation channel
    meta = {"title": "Surah Al-Mulk", "description": "x", "format_style": "quran_recitation"}
    vid = upload_meditation(d / "video.mp4", d / "thumbnail.jpg", meta, d, s)
    assert vid == "VIDok" and len(bodies) == 2
    assert bodies[0]["snippet"]["defaultAudioLanguage"] == "ar" and bodies[0]["snippet"]["categoryId"] == "22"
    assert set(bodies[1]["snippet"]) == {"title", "description", "tags", "categoryId"}
    assert bodies[1]["status"] == bodies[0]["status"] and (d / "uploaded.txt").read_text() == "VIDok"


def test_upload_does_not_retry_on_other_errors(s, fake_gapi, monkeypatch):
    import upload
    from meditation.publish import upload_meditation
    Path(s.token_file).write_text("{}")
    yt = mock.MagicMock()
    bodies = []

    def execute(req):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(upload, "get_youtube_service", lambda token_file=None, scopes=None: yt)
    monkeypatch.setattr(upload, "_execute_resumable", execute)
    yt.videos().insert.side_effect = lambda **kw: bodies.append(kw["body"]) or mock.MagicMock()
    d = _video_dir(s, "med_other")
    with pytest.raises(RuntimeError):
        upload_meditation(d / "video.mp4", d / "thumbnail.jpg", {"title": "Rain", "description": "x"}, d, s)
    assert len(bodies) == 1 and not (d / "publish_at.txt").exists() and not (d / "uploaded.txt").exists()


def test_held_video_is_not_uploaded_until_approved(s, fake_gapi, monkeypatch):
    import upload
    from meditation.publish import upload_meditation
    Path(s.token_file).write_text("{}")
    d = _video_dir(s)
    (d / "held_for_review.json").write_text(json.dumps({"reasons": ["x"]}))
    monkeypatch.setattr(upload, "get_youtube_service", lambda token_file=None, scopes=None: pytest.fail("must not reach YouTube"))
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
    s.max_unique_images, s.preset, s.visual_mode, s.use_claude = 3, "ultrafast", "photos", False
    s.min_seo_score = 0          # a 1-minute video can't carry chapters; this test is about the render
    res = pipeline.run_one(theme="ocean_waves", minutes=1, dry_run=True, s=s)
    assert res.state == "gate_passed", res.reasons
    info = med_render.probe(res.out_dir / "video.mp4")
    assert abs(info["duration"] - 60) <= 3 and (info["width"], info["height"]) == (320, 180) and info["has_audio"]
    for f in ("seo.json", "manifest.json", "thumbnail.jpg"):
        assert (res.out_dir / f).exists()
    assert not (res.out_dir / "work" / "segments").exists()


# ── director (Claude research / script / SEO) ───────────────────────────────────

from meditation import director as med_director  # noqa: E402
from meditation import scenes as med_scenes  # noqa: E402


def test_clean_script_clamps_and_validates_claude_output(s):
    concept = {"theme": "rain_sleep", "angle": "rainy cabin"}
    raw = {
        "scenes": [{"scene": "rain_window", "variant": "cozy_amber", "minutes_on_screen": 9},
                   {"scene": "not_a_scene", "variant": "x", "minutes_on_screen": 2},
                   {"scene": "moonlit_lake", "variant": "made_up", "minutes_on_screen": 0.2}],
        "music": {"base_hz": 5000, "chord": [0, 7, 99, 12], "beat_hz": 40, "rain": 3, "ocean": 0,
                  "wind": -1, "stream": 0.2, "bowls_per_minute": 9},
        "thumbnail_text": "DEEP RAIN SLEEP FOR TONIGHT AND MORE", "thumbnail_sub": "1 hour",
        "chapters": [{"minute": 5, "title": "Rain begins"}, {"minute": 20, "title": "Deep rest"},
                     {"minute": 999, "title": "too late"}, {"minute": 40, "title": "Stillness"}],
        "creative_notes": "x",
    }
    plan = med_director.clean_script(raw, concept, 60, s)
    assert [x["scene"] for x in plan["scenes"]] == ["rain_window", "moonlit_lake"]
    assert plan["scenes"][0]["seconds"] == 240 and plan["scenes"][1]["seconds"] == 90
    assert plan["scenes"][1]["variant"] in med_scenes.VARIANTS["moonlit_lake"]
    m = plan["music"]
    assert m["base_hz"] == 300 and 99 not in m["chord"] and m["beat_hz"] == 16 and m["bowls"] == 4
    assert m["textures"] == {"rain": 0.8, "stream": 0.2}
    assert len(plan["thumbnail_text"]) <= 20
    assert [c["minute"] for c in plan["chapters"]] == [0, 5, 20, 40]          # 0:00 added, 999 dropped


def test_clean_script_rejects_too_few_scenes(s):
    assert med_director.clean_script({"scenes": [{"scene": "cosmic", "variant": "rose", "minutes_on_screen": 2}]},
                                     {"theme": "deep_sleep"}, 60, s) is None


def test_chapters_need_three(s):
    assert med_director.clean_chapters([{"minute": 0, "title": "a"}, {"minute": 5, "title": "b"}], 60) == []


def test_without_api_key_local_planner_fills_every_stage(s, monkeypatch):
    import config
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    ok, why = med_director.claude_status(s)
    assert not ok and "ANTHROPIC_API_KEY" in why
    concept, by = med_director.research(s, [{"theme": "deep_sleep", "title": "x"}], "med_t", minutes=60)
    assert by == "local" and concept["theme"] in THEMES
    plan, by2 = med_director.write_script(concept, 60, s, "med_t")
    assert by2 == "local" and len(plan["scenes"]) >= 2 and len(plan["chapters"]) >= 3
    for sc in plan["scenes"]:
        assert sc["variant"] in med_scenes.VARIANTS[sc["scene"]]


def test_claude_request_uses_structured_output_and_parses_answer(s, monkeypatch):
    import anthropic
    import config
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-test")
    sent = {}
    answer = {"theme": "ocean_waves", "angle": "sunset sea for stress", "audience": "adults",
              "working_title": "Ocean Sunset", "keywords": ["ocean sounds"], "trend_notes": "rising"}

    class FakeMsgs:
        def create(self, **kw):
            sent.update(kw)
            return types.SimpleNamespace(
                stop_reason="end_turn", model=kw["model"],
                usage=types.SimpleNamespace(input_tokens=10, output_tokens=20),
                content=[types.SimpleNamespace(type="text", text=json.dumps(answer))])

    fake = types.SimpleNamespace(beta=types.SimpleNamespace(messages=FakeMsgs()))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **k: fake)
    s.web_research = True
    concept, by = med_director.research(s, [], "med_c", minutes=90)
    assert by == "claude" and concept["angle"] == "sunset sea for stress"
    assert sent["model"] == "claude-opus-5-5"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert sent["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in sent["betas"]
    assert sent["tools"][0]["type"] == "web_search_20260209"


def test_claude_refusal_falls_back_to_local(s, monkeypatch):
    import anthropic
    import config
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-test")

    class FakeMsgs:
        def create(self, **kw):
            return types.SimpleNamespace(stop_reason="refusal", model="m", stop_details=None,
                                         usage=types.SimpleNamespace(input_tokens=1, output_tokens=1), content=[])
    monkeypatch.setattr(anthropic, "Anthropic",
                        lambda **k: types.SimpleNamespace(beta=types.SimpleNamespace(messages=FakeMsgs())))
    concept, by = med_director.research(s, [], "med_r", theme="tibetan_bowls")
    assert by == "local" and concept["theme"] == "tibetan_bowls"


def test_every_scene_variant_resolves():
    for name, vs in med_scenes.VARIANTS.items():
        assert name in med_scenes.SCENES and name in med_scenes.SCENE_INFO and len(vs) >= 3
        for v in vs:
            assert med_scenes.resolve(name, v)[1] == v
    assert med_scenes.resolve("cosmic", "nope")[1] == next(iter(med_scenes.VARIANTS["cosmic"]))


def test_seo_adds_chapters_and_marks_claude_text(s, monkeypatch):
    monkeypatch.setattr(med_seo, "_llm_rewrite", lambda *a, **k: {
        "title": "Rain Sounds for Sleep 1 Hour | Cozy Cabin", "description": "Soft rain on a cabin window.",
        "tags": ["rain sounds"]})
    plan = {"chapters": [{"minute": 0, "title": "Settle in"}, {"minute": 20, "title": "Deep rest"},
                         {"minute": 75, "title": "Stillness"}]}
    meta = med_seo.build_metadata(THEMES["rain_sleep"], 60, s, "med_z", [], [], use_llm=True, plan=plan)
    assert meta["written_by"] == "claude" and meta["title"].startswith("Rain Sounds")
    assert "0:00 Settle in" in meta["description"] and "1:15:00 Stillness" in meta["description"]


def test_client_secrets_upload_validates_desktop_type(s, monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    import config
    from web import meditation as wm
    target = tmp_path / "client_secrets.json"
    monkeypatch.setattr(config, "YOUTUBE_CLIENT_SECRETS", target)

    class Req:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body
    bad = asyncio.run(wm.meditation_client_secrets(Req({"web": {"client_id": "a"}})))
    assert bad.status_code == 400 and not target.exists()
    ok = asyncio.run(wm.meditation_client_secrets(Req({"installed": {"client_id": "a", "client_secret": "b"}})))
    assert ok.status_code == 200 and json.loads(target.read_text())["installed"]["client_id"] == "a"
    assert wm._client_secrets_status()["ok"]
    # A 'web' client without a localhost redirect URI is accepted, with the one Google-side step spelled out …
    web_bare = asyncio.run(wm.meditation_client_secrets(Req({"web": {"client_id": "cid", "client_secret": "b",
                                                                     "project_id": "proj"}})))
    assert web_bare.status_code == 200
    st = wm._client_secrets_status()
    assert st["ok"] and st["needs_redirect_setup"] and st["redirect_uri"] == "http://localhost:8090/"
    assert st["console_url"].endswith("/oauthclient/cid?project=proj")
    import upload
    assert upload.oauth_client_info(json.loads(target.read_text()))["redirect"] == ("localhost", 8090, True)
    # a client file missing its secret is still refused
    bad2 = asyncio.run(wm.meditation_client_secrets(Req({"web": {"client_id": "a"}})))
    assert bad2.status_code == 400
    # … and accepted when it has one; the login then listens on that port.
    web_ok = {"web": {"client_id": "a", "client_secret": "b", "redirect_uris": ["http://localhost:8090/"]}}
    assert asyncio.run(wm.meditation_client_secrets(Req(web_ok))).status_code == 200
    assert wm._client_secrets_status()["ok"] and wm._client_secrets_status()["kind"] == "web"
    assert not wm._client_secrets_status()["needs_redirect_setup"]
    assert upload.oauth_client_info(web_ok)["redirect"] == ("localhost", 8090, True)


def test_approve_without_channel_explains_what_to_do(s, monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from web import meditation as wm
    d = tmp_path / "med_x"
    d.mkdir()
    (d / "video.mp4").write_bytes(b"x")
    (d / "seo.json").write_text(json.dumps({"title": "t", "description": "d"}))
    monkeypatch.setattr(wm, "_safe_dir", lambda slug: d)
    tok = tmp_path / "missing_token.json"

    class S:
        token_path = tok
    monkeypatch.setattr(wm, "_s", lambda: S)
    r = asyncio.run(wm.meditation_approve("med_x"))
    assert r.status_code == 409 and b"Connect channel" in r.body


@pytest.mark.e2e
def test_e2e_animated_dry_run_runs_all_ten_stages(s, monkeypatch):
    """Animated mode end to end, with the scene painter swapped for tiny FFmpeg test clips."""
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    import config
    import state_store
    from meditation import pipeline
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(pipeline, "_notify", lambda t: None)
    monkeypatch.setattr(state_store, "save", lambda *a, **k: None)

    def fake_render(plan, work, slug, check_stop):
        out = []
        (work / "scenes").mkdir(parents=True, exist_ok=True)
        for i, sc in enumerate(plan["scenes"]):
            clip = work / "scenes" / f"{i:02d}_{sc['scene']}.mp4"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"testsrc2=s=320x180:r=12:d=12", "-pix_fmt", "yuv420p", str(clip)], check=True)
            Image.new("RGB", (320, 180), (60 + 40 * i, 80, 120)).save(clip.with_suffix(".jpg"))
            out.append((clip, 14.0))
        return out
    monkeypatch.setattr(pipeline, "_render_scenes", fake_render)
    s.min_minutes, s.max_minutes, s.target_minutes = 1, 2, 1
    s.width, s.height, s.fps, s.preset, s.crf = 320, 180, 12, "ultrafast", 30
    s.min_seo_score = 0          # a 1-minute video can't carry chapters; this test is about the stages
    res = pipeline.run_one(theme="deep_sleep", minutes=1, dry_run=True, s=s)
    assert res.state == "gate_passed", res.reasons
    info = med_render.probe(res.out_dir / "video.mp4")
    assert abs(info["duration"] - 60) <= 3 and info["has_audio"]
    prog = json.loads((res.out_dir / "progress.json").read_text())
    assert [st["key"] for st in prog["stages"]][:2] == ["research", "script"]
    assert prog["state"] == "gate_passed"
    assert all(st["status"] in ("done", "skipped", "warning") for st in prog["stages"])
    plan = json.loads((res.out_dir / "plan.json").read_text())
    assert plan["concept_by"] == "local" and plan["plan"]["scenes"]
    for f in ("seo.json", "manifest.json", "thumbnail.jpg"):
        assert (res.out_dir / f).exists()


def test_stop_right_after_research_keeps_the_research_for_the_resume(s, monkeypatch):
    """The 13:02 run stopped after research with slug None, so the paid research was lost."""
    import runcontrol
    from meditation import pipeline
    monkeypatch.setattr(pipeline, "_notify", lambda t: None)
    concept = {"theme": "deep_sleep", "angle": "pytest snowy pines"}
    researched, scripted = [], []

    def research(s_, recent, slug, theme=None, minutes=None):
        researched.append(slug)
        return dict(concept), "claude"
    monkeypatch.setattr(med_director, "research", research)
    monkeypatch.setattr(runcontrol, "stop_requested", lambda f=None: True)
    first = pipeline.run_one(minutes=90, s=s)
    assert first.state == "stopped" and first.slug.startswith("med_") and "deep_sleep" in first.slug
    saved = json.loads((first.out_dir / "plan.json").read_text(encoding="utf-8"))
    assert saved["concept"]["angle"] == "pytest snowy pines" and saved["plan"] is None
    current = json.loads((s.out_root / "_current_run.json").read_text(encoding="utf-8"))
    assert current["slug"] == first.slug and current["state"] == "stopped"

    def write_script(concept_, minutes, s_, slug):
        scripted.append(slug)
        raise RuntimeError("pytest: stop the resumed run here")
    monkeypatch.setattr(med_director, "write_script", write_script)
    monkeypatch.setattr(runcontrol, "stop_requested", lambda f=None: False)
    second = pipeline.run_one(s=s)
    assert researched == ["med_research"] and scripted == [first.slug]   # research reused, not paid again
    assert second.state == "failed" and second.slug == first.slug


def test_login_never_uses_a_port_the_app_already_holds():
    """A Web client whose only redirect is http://127.0.0.1:8000/ while ytauto Studio runs on 8000 (seen on a Mac)."""
    import socket
    import upload
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    busy = held.getsockname()[1]
    try:
        client = {"web": {"client_id": "a", "client_secret": "b", "redirect_uris": [f"http://127.0.0.1:{busy}/"]}}
        info = upload.oauth_client_info(client)
        assert info["ok"] and info["needs_redirect_setup"] and info["redirect"] == ("localhost", 8090, True)
        assert str(busy) in info["message"] and "http://localhost:8090/" in info["message"]
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        spare = free.getsockname()[1]
        free.close()
        client["web"]["redirect_uris"].append(f"http://localhost:{spare}/")
        info = upload.oauth_client_info(client)                    # a second, free address is used instead
        assert info["redirect"] == ("localhost", spare, True) and not info["needs_redirect_setup"]
    finally:
        held.close()


def test_busy_login_port_error_names_the_port(monkeypatch):
    import upload
    from web import channel_seo
    monkeypatch.setattr(upload, "_check_secrets_type", lambda: {"redirect": ("127.0.0.1", 8000, True)})
    monkeypatch.setattr(upload.YOUTUBE_CLIENT_SECRETS.__class__, "exists", lambda self: True)

    class Flow:
        def run_local_server(self, **k):
            raise OSError(48, "Address already in use")
    import google_auth_oauthlib.flow as gflow
    monkeypatch.setattr(gflow.InstalledAppFlow, "from_client_secrets_file", classmethod(lambda cls, *a, **k: Flow()))
    with pytest.raises(upload.LoginPortBusy) as err:
        upload.run_login(["x"])
    msg = channel_seo._login_error(err.value)
    assert "Port 8000" in msg and "http://localhost:8090/" in msg and "8090 is busy" not in msg
