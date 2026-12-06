"""Fresh niche music per video: the brief, the ElevenLabs composer, the track library with rotation,
the quality check, real nature sounds and the cost management around them."""
import json
import wave

import numpy as np
import pytest

from meditation import director, music, music_ai, settings as ms
from meditation.themes import THEMES

SR = 22050


def _wav(path, x, sr=SR):
    path.parent.mkdir(parents=True, exist_ok=True)
    y = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(y.tobytes())
    return path


def _music(seconds, seed=0):
    """Changing, never-repeating 'music': chords that move plus a little noise."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    x = np.zeros_like(t)
    for k in range(int(seconds / 2) + 1):
        seg = (t >= 2 * k) & (t < 2 * k + 2)
        for f in rng.uniform(150, 900, 3):
            x[seg] += 0.08 * np.sin(2 * np.pi * f * t[seg])
    return x + 0.01 * rng.standard_normal(t.size)


@pytest.fixture
def s(tmp_path):
    st = ms.MeditationSettings()
    st.output_dir = str(tmp_path / "out")
    st.ai_music_dir = str(tmp_path / "music_ai")
    st.music_dir = str(tmp_path / "music")
    st.sfx_dir = str(tmp_path / "sfx")
    st.use_claude = False
    st.ai_music_track_minutes = 1.0
    return st


@pytest.fixture
def paid(monkeypatch):
    """ElevenLabs key set, AI switch on, cost log in memory, composer faked with real audio."""
    log, calls = [], []
    import ai_guard
    import cost_tracker
    monkeypatch.setattr(music_ai, "api_key", lambda: "k")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    monkeypatch.setattr(ai_guard, "check", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(cost_tracker, "get_all", lambda: list(log))
    monkeypatch.setattr(cost_tracker, "log_fixed_cost",
                        lambda stage, model, cost, slug="", keyword="": log.append(
                            {"stage": stage, "model": model, "cost_usd": cost, "slug": slug}))

    def fake_compose(prompt, seconds, dest, session=None):
        calls.append(prompt)
        return _wav(dest, _music(seconds, seed=len(calls)))
    monkeypatch.setattr(music_ai, "compose_track", fake_compose)
    return log, calls


def _past_video(s, name, style):
    d = s.out_root / name
    d.mkdir(parents=True)
    (d / "plan.json").write_text(json.dumps({"plan": {"music": {"brief": {"style": style}}}}), encoding="utf-8")


# ── M1 brief ────────────────────────────────────────────────────────────────────

def test_recent_styles_are_read_and_never_repeated(s):
    _past_video(s, "med_a", "felt piano lullaby")
    _past_video(s, "med_b", "Deep Ambient Drone")
    recent = music_ai.recent_styles(s.out_root)
    assert recent == ["felt piano lullaby", "Deep Ambient Drone"]
    th = THEMES["deep_sleep"]
    for seed in range(20):
        b = music_ai.local_brief(th, recent, str(seed))
        assert music_ai._norm(b["style"]) not in {"felt piano lullaby", "deep ambient drone"}
    assert "felt piano lullaby" in music_ai.avoid_text(s.out_root)


def test_claude_brief_is_kept_unless_it_repeats_a_recent_style():
    th = THEMES["anxiety_relief"]
    raw = {"style": "  Harp and   Rain Strings ", "instruments": ["harp", "strings", ""], "tempo_bpm": 300,
           "mood": "soft, open", "trend_note": "harp is rising in the niche"}
    b = music_ai.clean_brief(raw, th, ["felt piano lullaby"])
    assert b["style"] == "Harp and Rain Strings" and b["instruments"] == ["harp", "strings"]
    assert b["tempo_bpm"] == 100 and b["by"] == "claude"
    again = music_ai.clean_brief(raw, th, ["harp and rain strings"])
    assert again["by"] == "local" and music_ai._norm(again["style"]) != "harp and rain strings"
    assert music_ai.clean_brief(None, th, [])["by"] == "local"


def test_script_schema_and_plans_carry_the_music_brief(s):
    props = director._script_schema()["properties"]["music"]
    assert "brief" in props["required"] and "style" in props["properties"]["brief"]["properties"]
    concept = {"theme": "deep_sleep", "angle": "x"}
    plan = director.local_script(concept, 30, s, "med_x")
    assert plan["music"]["brief"]["style"]
    th = director.sound_recipe(concept, plan)
    assert th["music_brief"] == plan["music"]["brief"] and th["key"] == "deep_sleep"


def test_compose_prompt_is_instrumental_and_follows_the_brief():
    b = {"style": "handpan meditation", "instruments": ["handpan", "drone"], "tempo_bpm": 64, "mood": "open"}
    p = music_ai.compose_prompt(b, THEMES["tibetan_bowls"], part=2)
    assert "handpan, drone" in p and "64 BPM" in p and "no vocals" in p and "no drums" in p
    assert "soft, sparse percussion" in music_ai.compose_prompt({**b, "style": "lo-fi focus beats"}, {}, 1)


# ── M4 quality ──────────────────────────────────────────────────────────────────

def test_quality_check_passes_music_and_catches_bad_audio(tmp_path):
    good = music_ai.check_track(_wav(tmp_path / "good.wav", _music(40)), expect_s=40)
    assert good["ok"], good
    silent = music_ai.check_track(_wav(tmp_path / "silent.wav", np.zeros(SR * 30)))
    assert not silent["ok"] and any("silent" in p for p in silent["problems"])
    clip = music_ai.check_track(_wav(tmp_path / "clip.wav", np.sign(_music(30)) * 1.0))
    assert not clip["ok"] and any("clipping" in p for p in clip["problems"])
    piece = _music(5, seed=3)
    looped = music_ai.check_track(_wav(tmp_path / "loop.wav", np.tile(piece, 8)))
    assert not looped["ok"] and any("repeated" in p for p in looped["problems"])
    short = music_ai.check_track(_wav(tmp_path / "short.wav", _music(20)), expect_s=60)
    assert any("too short" in p for p in short["problems"])


# ── M2 composer + library ───────────────────────────────────────────────────────

def test_new_tracks_are_composed_logged_and_kept_in_the_library(s, paid, tmp_path):
    log, calls = paid
    th = {**THEMES["deep_sleep"], "key": "deep_sleep",
          "music_brief": {"style": "celestial music box", "instruments": ["music box"], "tempo_bpm": 58, "mood": "dreamy"}}
    paths, rep = music_ai.tracks_for_video(th, tmp_path / "w1", s, "med_one")
    assert len(paths) == 2 and all(p.exists() for p in paths) and len(calls) == 2
    assert len(rep["generated"]) == 2 and rep["cost_usd"] == pytest.approx(0.30)
    assert [e["slug"] for e in log] == ["med_one", "med_one"] and log[0]["stage"] == "meditation_music"
    idx = music_ai.load_index(music_ai.library_dir(s))
    assert idx["history"] == ["med_one"] and all(t["used_by"] == ["med_one"] for t in idx["tracks"])
    assert all(t["niche"] == "deep_sleep" and t["style"] == "celestial music box" for t in idx["tracks"])
    # resuming the same video costs nothing
    again, _ = music_ai.tracks_for_video(th, tmp_path / "w1", s, "med_one")
    assert again == paths and len(calls) == 2


def test_without_new_music_recent_tracks_are_never_reused_but_old_ones_are(s, paid, tmp_path, monkeypatch):
    log, calls = paid
    th = {**THEMES["deep_sleep"], "key": "deep_sleep"}
    first, _ = music_ai.tracks_for_video(th, tmp_path / "w1", s, "med_one")
    monkeypatch.setattr(music_ai, "api_key", lambda: "")          # no key now
    s.music_avoid_recent = 1
    paths, rep = music_ai.tracks_for_video(th, tmp_path / "w2", s, "med_two")
    assert paths == [] and "ELEVENLABS_API_KEY" in rep["skipped"]  # med_one was the last video
    music_ai.mark_used(music_ai.load_index(music_ai.library_dir(s)), [], "med_two")
    idx = music_ai.load_index(music_ai.library_dir(s))
    idx["history"].append("med_two")
    music_ai.save_index(music_ai.library_dir(s), idx)
    paths, rep = music_ai.tracks_for_video(th, tmp_path / "w3", s, "med_three")
    assert sorted(p.name for p in paths) == sorted(p.name for p in first) and len(rep["reused"]) == 2
    assert len(calls) == 2                                          # reuse is free


def test_the_video_budget_and_the_ai_switch_stop_paid_music(s, paid, tmp_path, monkeypatch):
    log, calls = paid
    th = {**THEMES["deep_sleep"], "key": "deep_sleep"}
    log.append({"stage": "meditation_script", "cost_usd": 1.90, "slug": "med_cap"})
    s.max_cost_per_video_usd = 2.0
    paths, rep = music_ai.tracks_for_video(th, tmp_path / "w", s, "med_cap")
    assert not calls and "video budget" in rep["skipped"]
    s.max_cost_per_video_usd = 2.10                                   # room for one $0.15 track only
    paths, rep = music_ai.tracks_for_video(th, tmp_path / "w2", s, "med_cap")
    assert len(calls) == 1 and "video budget" in rep["skipped"]
    import ai_guard
    monkeypatch.setattr(ai_guard, "check", lambda *a, **k: (False, "switched off on the Costs page"))
    paths, rep = music_ai.tracks_for_video(th, tmp_path / "w3", s, "med_off")
    assert len(calls) == 1 and "switched off" in rep["skipped"]


def test_a_bad_track_is_discarded(s, paid, tmp_path, monkeypatch):
    log, calls = paid
    monkeypatch.setattr(music_ai, "compose_track",
                        lambda prompt, seconds, dest, session=None: _wav(dest, np.zeros(int(seconds * SR))))
    paths, rep = music_ai.tracks_for_video({**THEMES["deep_sleep"], "key": "deep_sleep"}, tmp_path / "w", s, "med_bad")
    assert paths == [] and len(rep["rejected"]) == 2 and rep["cost_usd"] == pytest.approx(0.30)
    assert not any((music_ai.library_dir(s) / r["file"]).exists() for r in rep["rejected"])


def test_compose_track_calls_the_music_api(tmp_path, monkeypatch):
    sent = {}

    class R:
        ok, status_code, content, text = True, 200, b"x" * 30_000, ""

    class H:
        def post(self, url, headers=None, json=None, timeout=None):
            sent.update(url=url, headers=headers, json=json)
            return R()
    monkeypatch.setattr(music_ai, "api_key", lambda: "secret")
    music_ai.compose_track("calm piano", 180, tmp_path / "t.mp3", session=H())
    assert sent["url"].endswith("/v1/music") and sent["headers"]["xi-api-key"] == "secret"
    assert sent["json"]["music_length_ms"] == 180_000 and sent["json"]["force_instrumental"] is True


def test_soundtrack_plays_the_new_ai_tracks(s, paid, tmp_path):
    th = {**THEMES["deep_sleep"], "key": "deep_sleep", "music_categories": ["piano"]}
    s.ai_sfx = False
    res = music.build_soundtrack(th, 100.0, tmp_path / "work", s, "med_mix")
    assert res.provider == "elevenlabs" and len(res.library_tracks) == 2 and res.path.exists()
    assert len(res.ai_music["generated"]) == 2


def test_provider_library_uses_ai_music_only_with_a_key(s, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert music._active_ai_music_provider(s) is None
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    assert music._active_ai_music_provider(s) == "elevenlabs"
    s.ai_music = False
    assert music._active_ai_music_provider(s) is None


# ── M3 nature sounds ────────────────────────────────────────────────────────────

def test_nature_sound_is_made_once_per_video_until_the_stem_has_enough(s, paid, tmp_path, monkeypatch):
    log, _ = paid
    import requests

    class R:
        ok, status_code = True, 200
        content = (_wav(tmp_path / "rain.wav", 0.2 * np.random.default_rng(1).standard_normal(SR * 30))).read_bytes()
    sent = []
    monkeypatch.setattr(requests, "post", lambda url, **k: sent.append(k["json"]) or R())
    out = music_ai.ensure_sfx_stem("rain_window", s.sfx_path, s, "med_rain", have=0)
    assert out and out.exists() and sent[0]["duration_seconds"] == 30.0
    assert log[-1]["stage"] == "meditation_sfx" and log[-1]["slug"] == "med_rain"
    assert music_ai.ensure_sfx_stem("rain_window", s.sfx_path, s, "med_x", have=3) is None
    assert music_ai.ensure_sfx_stem("unknown", s.sfx_path, s, "med_x") is None
    assert len(sent) == 1


# ── M5 costs ────────────────────────────────────────────────────────────────────

def test_costs_per_video_and_the_estimate(s, monkeypatch):
    entries = [
        {"slug": "med_a", "stage": "meditation_script", "cost_usd": 0.30, "timestamp": "2026-12-01"},
        {"slug": "med_a", "stage": "meditation_research_web_search", "cost_usd": 0.05, "timestamp": "2026-12-01"},
        {"slug": "med_a", "stage": "meditation_vision", "cost_usd": 0.05, "timestamp": "2026-12-01"},
        {"slug": "med_a", "stage": "meditation_music", "cost_usd": 0.90, "timestamp": "2026-12-01"},
        {"slug": "med_research", "stage": "meditation_research", "cost_usd": 0.2, "timestamp": "2026-12-01"},
        {"slug": "x", "stage": "tutorial_plan", "cost_usd": 1.0, "timestamp": "2026-12-01"},
    ]
    c = music_ai.video_costs(entries)
    assert list(c) == ["med_a"]
    assert c["med_a"]["total"] == 1.30 and c["med_a"]["music"] == 0.90 and c["med_a"]["web_search"] == 0.05
    assert c["med_a"]["vision"] == 0.05 and c["med_a"]["claude"] == 0.30
    monkeypatch.setattr(music_ai, "api_key", lambda: "")
    est = music_ai.estimate(s, entries=entries)
    assert est["claude_and_vision"] == 0.4 and est["music"] == 0 and not est["music_on"]
    monkeypatch.setattr(music_ai, "api_key", lambda: "k")
    import ai_guard
    monkeypatch.setattr(ai_guard, "check", lambda *a, **k: (True, "ok"))
    s.ai_music_track_minutes, s.uploads_per_day = 3.0, 2
    est = music_ai.estimate(s, entries=entries)
    assert est["music"] == 0.9 and est["per_video"] == pytest.approx(1.5) and est["per_month"] == 90.0


def test_meditation_costs_are_tagged_with_the_running_video(monkeypatch):
    import cost_tracker
    rows = []
    monkeypatch.setattr(cost_tracker, "_insert_entries", lambda e: rows.extend(e))
    monkeypatch.setattr(cost_tracker, "_migrate_json_once", lambda: None)
    cost_tracker.set_default_slug("med_now")
    try:
        cost_tracker.log_usage("meditation_vision", "claude-sonnet-4-6", 10, 10)
        cost_tracker.log_usage("tutorial_plan", "claude-sonnet-4-6", 10, 10)
        cost_tracker.log_fixed_cost("meditation_music", "elevenlabs_music", 0.45, slug="med_other")
    finally:
        cost_tracker.set_default_slug("")
    assert [r["slug"] for r in rows] == ["med_now", "", "med_other"]


def test_music_feature_has_its_own_ai_switch():
    import ai_guard
    assert ai_guard.feature_for_stage("meditation_music") == "meditation_music"
    assert ai_guard.feature_for_stage("meditation_sfx") == "meditation_music"
    assert ai_guard.feature_for_stage("meditation_script") == "meditation_director"


def test_settings_validate_the_music_budget():
    st = ms.MeditationSettings()
    assert st.validate() == [] or not any("music" in p or "cost" in p for p in st.validate())
    st.ai_music_track_minutes, st.max_cost_per_video_usd = 9, -1
    probs = " ".join(st.validate())
    assert "ai_music_track_minutes" in probs and "negative" in probs


def test_routes_estimate_and_import(s, monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from web import meditation as routes
    monkeypatch.setattr(routes, "_s", lambda: s)
    monkeypatch.setattr(music_ai, "api_key", lambda: "")
    app = FastAPI()
    app.include_router(routes.router)
    c = TestClient(app)
    assert c.get("/api/meditation/cost-estimate").json()["music_on"] is False
    good = _wav(tmp_path / "up.wav", _music(20)).read_bytes()
    r = c.post("/api/meditation/audio-import", data={"folder": "rain_window"},
               files={"file": ("my rain.wav", good, "audio/wav")})
    assert r.status_code == 200 and (s.sfx_path / "rain_window" / "my_rain.wav").exists()
    assert c.post("/api/meditation/audio-import", data={"folder": "../x"},
                  files={"file": ("a.wav", good, "audio/wav")}).status_code == 400
    silent = _wav(tmp_path / "s.wav", np.zeros(SR * 10)).read_bytes()
    r = c.post("/api/meditation/audio-import", data={"folder": "piano"}, files={"file": ("s.wav", silent, "audio/wav")})
    assert r.status_code == 400 and "quality" in r.json()["error"]
    assert not (s.music_path / "piano" / "s.wav").exists()
