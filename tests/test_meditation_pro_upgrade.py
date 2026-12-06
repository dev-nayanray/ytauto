"""Tests for the 4-phase Meditation Studio competitor-grade upgrade."""
from __future__ import annotations

import io
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from meditation import director, footage, music, publish, quran, render, seo, settings as ms, thumbnail
from meditation.themes import THEMES


def _png_bytes(color: tuple[int, int, int], size=(160, 90)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _write_wav(path: Path, seconds: float = 16.0, freq: float = 220.0) -> Path:
    sr = 44100
    n = int(seconds * sr)
    t = np.arange(n, dtype=np.float32) / sr
    sig = (np.sin(2 * np.pi * freq * t) * 0.3 * 32767).astype(np.int16)
    stereo = np.stack([sig, sig], axis=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(stereo.tobytes())
    return path


# ── Phase 1: Vision/mood QA, Pixabay, local vault, color grading, thumbnails ──

def test_inspect_preview_rejects_daytime_shots_for_night_mood():
    bright_day = _png_bytes((210, 220, 230))
    ok, score, reason = footage.inspect_preview_bytes(bright_day, mood="night")
    assert not ok and "too bright" in reason

    moody_night = Image.new("RGB", (160, 90), (20, 32, 60))
    ImageDraw.Draw(moody_night).ellipse((40, 20, 120, 70), fill=(120, 160, 210))
    buf = io.BytesIO()
    moody_night.save(buf, "PNG")
    ok2, score2, _ = footage.inspect_preview_bytes(buf.getvalue(), mood="night")
    assert ok2 and score2 >= 5.0


def test_color_grade_embedded_in_loop_filter():
    flt = footage.loop_filter(30.0, 1920, 1080, 24, 2.5, grade="cozy_warm")
    assert "colorbalance=" in flt and "vignette=" in flt
    plain = footage.loop_filter(30.0, 1920, 1080, 24, 2.5)
    assert "colorbalance=" not in plain


def test_search_pixabay_and_local_vault(tmp_path):
    class R:
        ok, status_code = True, 200

        def json(self):
            return {"hits": [
                {"id": 99, "duration": 25, "tags": "rain, window, night", "user": "PixUser",
                 "pageURL": "https://pixabay.com/videos/99/",
                 "videos": {"large": {"url": "https://cdn/99.mp4", "width": 3840, "height": 2160, "thumbnail": "t"}}},
                {"id": 100, "duration": 25, "tags": "woman dancing traffic", "user": "Skip",
                 "pageURL": "https://pixabay.com/videos/100/",
                 "videos": {"large": {"url": "https://cdn/100.mp4", "width": 3840, "height": 2160}}},
            ]}

    class Sess:
        def get(self, *a, **k):
            return R()

    pb = footage.search_pixabay("rain window night", 1920, 1080, "pbkey", Sess())
    assert len(pb) == 1 and pb[0]["id"] == "pb_99" and pb[0]["source"] == "pixabay_video"

    # Local vault discovery
    vdir = tmp_path / "vault" / "rain_sleep"
    vdir.mkdir(parents=True)
    clip = vdir / "rain_window_4k.mp4"
    clip.write_bytes(b"dummy")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(footage, "probe_duration", lambda p: 30.0)
        vcands = footage.search_vault(tmp_path / "vault", "rain_sleep", "rain window")
    assert len(vcands) == 1 and vcands[0]["source"] == "local_vault"


def test_thumbnail_pick_cover_prefers_vision_scores_and_mood(tmp_path):
    # Bright busy billboard-like image vs moody night scene
    billboard = tmp_path / "billboard.jpg"
    im_b = Image.new("RGB", (640, 360), (225, 225, 225))
    d = ImageDraw.Draw(im_b)
    for x in range(0, 640, 12):
        d.line([(x, 0), (x, 360)], fill=(10, 10, 10), width=3)
    im_b.save(billboard)

    moody = tmp_path / "moody.jpg"
    im_m = Image.new("RGB", (640, 360), (24, 34, 58))
    ImageDraw.Draw(im_m).ellipse((180, 60, 460, 280), fill=(180, 120, 60))
    im_m.save(moody)

    # Even without vision scores, mood="night" rejects the harsh bright billboard
    assert thumbnail.pick_cover([billboard, moody], mood="night") == moody
    # With vision scores, higher-rated hero frame always wins
    assert thumbnail.pick_cover([billboard, moody], mood="day",
                                scores={"billboard.jpg": 2.0, "moody.jpg": 9.2}) == moody


@pytest.mark.parametrize("style", ["cozy_ambience", "scenic_4k", "deep_sleep", "quran", "classic"])
def test_all_five_thumbnail_templates_render_cleanly(tmp_path, style):
    src = tmp_path / "hero.jpg"
    Image.new("RGB", (1920, 1080), (35, 55, 85)).save(src)
    out = thumbnail.make_thumbnail(
        [src], "HEAVY RAIN NIGHT", "Cozy Window Ambience", tmp_path / f"thumb_{style}.jpg",
        style=style, mood="night", badge="8 HOURS • 4K",
    )
    im = Image.open(out)
    assert im.size == (1280, 720) and out.stat().st_size < 2 * 1024 * 1024


def test_director_grounding_prevents_unbacked_instrument_claims(tmp_path):
    s = ms.MeditationSettings()
    s.music_dir = str(tmp_path / "music")
    s.sfx_dir = str(tmp_path / "sfx")
    assets, txt = director._audio_grounding(s, THEMES["rain_sleep"])
    assert not assets["has_real_music"] and not assets["has_real_sfx"]
    assert "DO NOT mention 'piano', 'handpan'" in txt

    # Once real piano & rain stems exist, grounding reflects them
    (tmp_path / "music" / "piano").mkdir(parents=True)
    (tmp_path / "music" / "piano" / "soft.mp3").write_bytes(b"123")
    (tmp_path / "sfx" / "rain_window").mkdir(parents=True)
    (tmp_path / "sfx" / "rain_window" / "rain.wav").write_bytes(b"123")
    assets2, txt2 = director._audio_grounding(s, THEMES["cozy_fireplace"])
    assert "piano" in assets2["music_categories"]
    assert "rain_window" in assets2["sfx_stems"]
    assert "Real music instruments available: piano" in txt2


# ── Phase 2: Categorized music/SFX library & 3-bus audio mixer ────────────────

def test_categorized_music_and_3bus_soundtrack_with_fade_out(tmp_path):
    s = ms.MeditationSettings()
    s.music_dir = str(tmp_path / "music")
    s.sfx_dir = str(tmp_path / "sfx")
    s.music_fade_out_minutes = 1
    s.binaural = True
    music.ensure_library_dirs(s)
    assert (tmp_path / "music" / "piano").is_dir() and (tmp_path / "sfx" / "rain_window").is_dir()

    _write_wav(tmp_path / "music" / "piano" / "felt_piano.wav", seconds=20.0, freq=261.6)
    _write_wav(tmp_path / "sfx" / "rain_window" / "real_rain.wav", seconds=16.0, freq=140.0)

    # Categorized lookup returns piano for cozy_fireplace, NOT for rain_sleep (pure ambience)
    assert len(music.library_tracks(s.music_path, THEMES["cozy_fireplace"]["music_categories"])) == 1
    assert music.library_tracks(s.music_path, THEMES["rain_sleep"]["music_categories"]) == []

    # Build a real 12s mixed soundtrack via FFmpeg 3-bus mixer
    res = music.build_soundtrack(THEMES["cozy_fireplace"], 12.0, tmp_path / "work", s, "med_3bus")
    assert res.path.exists() and res.path.stat().st_size > 10_000
    assert res.library_tracks == ["felt_piano.wav"]
    assert "rain_window" in res.sfx_stems
    assert res.provider == "library"


# ── Phase 3: Competitor archetypes + Quran mode ───────────────────────────────

def test_archetype_resolution_and_local_script_counts():
    s = ms.MeditationSettings()
    assert director.resolve_format_style("rain_sleep", s) == "ambient_room"
    assert director.resolve_format_style("scenic_4k", s) == "scenic_film"
    assert director.resolve_format_style("deep_sleep", s) == "deep_sleep_music"
    assert director.resolve_format_style("quran_recitation", s) == "quran_recitation"

    p_room = director.local_script({"theme": "rain_sleep"}, 60, s, "seed1")
    assert len(p_room["scenes"]) == 1

    s.scenic_clips_count = 12
    p_scenic = director.local_script({"theme": "scenic_4k"}, 60, s, "seed2")
    assert len(p_scenic["scenes"]) >= 6


def test_quran_ass_subtitles_and_channel_separation_guard(tmp_path):
    ass = quran.write_ayah_subtitles(
        [{"number": 1, "arabic": "الرَّحْمَٰنُ", "english": "The Most Merciful", "start": 1.5, "end": 5.0}],
        "Surah Ar-Rahman", "Mishary Rashid Alafasy", tmp_path / "ayahs.ass",
    )
    txt = ass.read_text(encoding="utf-8")
    assert "Style: Arabic" in txt and "Style: English" in txt
    assert "الرَّحْمَٰنُ" in txt and "1. The Most Merciful" in txt

    safe_med, msg_med = quran.check_quran_channel_safety("SereneScape", "Deep Sleep Music, 432 Hz")
    assert not safe_med and "SereneScape" in msg_med

    safe_q, _ = quran.check_quran_channel_safety("Al-Sakinah Quran Recitation", "Peaceful Quran Tilawat")
    assert safe_q


def test_quran_seo_and_playlist_auto_assignment(tmp_path):
    pkg = quran.QuranAudioPackage(
        surah_number=55, surah_name="Surah Ar-Rahman", surah_english="The Most Merciful",
        reciter_id="Alafasy_128kbps", reciter_name="Mishary Rashid Alafasy",
        audio_path=tmp_path / "a.m4a", ass_path=tmp_path / "a.ass",
        duration_s=900.0, ayah_count=78, credits=["EveryAyah"],
    )
    meta = seo.build_metadata(THEMES["quran_recitation"], 15.0, ms.MeditationSettings(),
                              "med_q1", [], [], use_llm=False, quran_pkg=pkg)
    assert "Surah Ar-Rahman" in meta["title"] and "Mishary Rashid Alafasy" in meta["title"]
    assert meta["playlist"] == "Quran Recitation" and meta["format_style"] == "quran_recitation"

    # Mock YouTube playlist creation + insertion
    calls = []

    class FakeYT:
        def playlists(self):
            class PL:
                def list(self, **k):
                    return type("E", (), {"execute": lambda self_: {"items": []}})()

                def insert(self, **k):
                    calls.append(("create_pl", k["body"]["snippet"]["title"]))
                    return type("E", (), {"execute": lambda self_: {"id": "PL123"}})()
            return PL()

        def playlistItems(self):
            class PI:
                def insert(self, **k):
                    calls.append(("add_item", k["body"]["snippet"]["playlistId"], k["body"]["snippet"]["resourceId"]["videoId"]))
                    return type("E", (), {"execute": lambda self_: {"id": "PI1"}})()
            return PI()

    pl_id = publish.ensure_playlist_and_add(FakeYT(), "VID999", "Rain Sounds")
    assert pl_id == "PL123"
    assert ("create_pl", "Rain Sounds") in calls and ("add_item", "PL123", "VID999") in calls


# ── Phase 4: Bitrate caps, 12h limit, 9:16 Short, and Studio API routes ───────

def test_10h_duration_allowed_and_bitrate_caps_defined():
    s = ms.MeditationSettings(max_minutes=600, target_minutes=480, resolution="2160p")
    s.apply_resolution()
    assert s.validate() == []
    assert s.effective_maxrate_mbps == 20.0
    s.max_bitrate_mbps = 8.5
    assert s.effective_maxrate_mbps == 8.5


def test_render_short_creates_vertical_1080x1920_clip(tmp_path):
    from assemble import _ffmpeg
    hero = tmp_path / "hero.mp4"
    aud = _write_wav(tmp_path / "aud.wav", seconds=20.0)
    _ffmpeg("-f", "lavfi", "-i", "color=c=navy:s=640x360:r=24", "-t", "5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(hero))
    out = render.render_short(hero, aud, tmp_path / "short.mp4", short_seconds=15.0, start_offset_s=0.0)
    info = render.probe(out)
    assert (info["width"], info["height"]) == (1080, 1920)
    assert info["has_audio"] and 14.0 <= info["duration"] <= 16.0


def test_studio_api_init_libraries_and_regenerate_thumbnail(tmp_path, monkeypatch):
    import asyncio
    import json
    from web import meditation as wm

    class _Req:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    monkeypatch.setattr(ms, "SETTINGS_FILE", tmp_path / "meditation_settings.json")
    ms.save({
        "output_dir": str(tmp_path / "out"),
        "music_dir": str(tmp_path / "music"),
        "sfx_dir": str(tmp_path / "sfx"),
        "footage_vault_dir": str(tmp_path / "vault"),
    })

    r1 = asyncio.run(wm.meditation_init_libraries())
    assert r1.status_code == 200 and json.loads(r1.body)["ok"]
    assert (tmp_path / "music" / "piano").is_dir()
    assert (tmp_path / "sfx" / "fireplace_crackle").is_dir()
    assert (tmp_path / "vault" / "scenic_4k").is_dir()

    # Status payload exposes new competitor controls & libraries
    r_st = asyncio.run(wm.meditation_status())
    st = json.loads(r_st.body)
    assert "ambient_room" in st["format_styles"] and "quran_recitation" in st["format_styles"]
    assert "piano" in st["music_categories"] and "rain_window" in st["sfx_stems"]
    assert "Alafasy_128kbps" in st["quran_reciters"]

    # Create a mock video folder with a preview frame and restyle its thumbnail
    vdir = tmp_path / "out" / "med_20261203_rain_sleep_60m"
    (vdir / "work" / "footage").mkdir(parents=True)
    Image.new("RGB", (640, 360), (20, 35, 55)).save(vdir / "work" / "footage" / "00_loop_1920x1080.jpg")
    (vdir / "manifest.json").write_text('{"theme": "rain_sleep", "minutes": 60}', encoding="utf-8")

    r2 = asyncio.run(wm.meditation_regenerate_thumbnail(
        "med_20261203_rain_sleep_60m",
        _Req({"style": "cozy_ambience", "label": "RAINY NIGHT", "badge": "8 HOURS"}),
    ))
    assert r2.status_code == 200 and json.loads(r2.body)["ok"]
    assert (vdir / "thumbnail.jpg").exists()
