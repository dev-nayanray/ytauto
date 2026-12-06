"""Phase 3 of the meditation quality overhaul: the user's own theme and clip count per video."""
import json

import pytest

from meditation import custom, director, settings as ms


@pytest.fixture
def s(tmp_path):
    st = ms.MeditationSettings()
    st.output_dir = str(tmp_path / "out")
    st.use_claude = False
    return st


def test_clean_brief_validates_and_normalises():
    assert custom.clean_brief(None) is None
    assert custom.clean_brief({"text": "  "}) is None
    b = custom.clean_brief({"text": "  Kyoto   temple garden in rain ", "mood": "night", "purpose": "sleep",
                            "clips": "24"})
    assert b == {"text": "Kyoto temple garden in rain", "mood": "night", "purpose": "sleep", "clips": 24}
    assert custom.clean_brief({"clips": 12}) == {"text": "", "mood": "", "purpose": "", "clips": 12}
    for bad in ({"text": "x", "mood": "noon"}, {"text": "x", "purpose": "party"}, {"text": "x", "clips": 3},
                {"text": "x", "clips": 41}, {"text": "x", "clips": "many"}, {"text": "1234 !!"}):
        with pytest.raises(ValueError):
            custom.clean_brief(bad)
    assert len(custom.clean_brief({"text": "a" * 300})["text"]) == 120


@pytest.mark.parametrize("text,purpose,expected", [
    ("Thunderstorm over a mountain cabin", "", "heavy_rain_thunder"),
    ("Kyoto temple garden in rain at night", "", "rain_sleep"),
    ("Waves on a black sand beach in Iceland", "", "ocean_waves"),
    ("Milky way over the desert", "", "night_sky"),
    ("Lofoten fjords from above", "", "scenic_4k"),
    ("Something calm", "focus", "forest_focus"),
    ("Something calm", "meditation", "tibetan_bowls"),
])
def test_base_theme_picks_the_closest_built_in_theme(text, purpose, expected):
    assert custom.base_theme({"text": text, "purpose": purpose, "mood": ""}) == expected


def test_apply_to_theme_never_changes_the_built_in_theme():
    from meditation.themes import THEMES
    before = dict(THEMES["rain_sleep"])
    th = custom.apply_to_theme(THEMES["rain_sleep"], {"mood": "dusk", "purpose": "focus"})
    assert th["mood"] == "dusk" and th["purpose"] == "focus" and THEMES["rain_sleep"] == before


def test_research_keeps_the_users_subject(s, monkeypatch):
    prompts = []

    def ask(s_, schema, prompt, slug, stage, web_search=False, effort="medium"):
        prompts.append(prompt)
        return None                              # Claude unavailable: the local planner must keep the brief
    monkeypatch.setattr(director, "_ask", ask)
    brief = {"text": "Kyoto temple garden in rain", "mood": "night", "purpose": "sleep", "clips": None}
    concept, by = director.research(s, [], "t", theme="rain_sleep", minutes=90, brief=brief)
    assert by == "local" and concept["angle"] == "Kyoto temple garden in rain"
    assert concept["keywords"][0] == "kyoto temple garden in rain"
    assert "THIS exact video" in prompts[0] and "Kyoto temple garden in rain" in prompts[0]


def test_pipeline_uses_the_brief_and_the_clip_count_for_this_run_only(s, monkeypatch):
    from meditation import pipeline
    monkeypatch.setattr(pipeline, "_notify", lambda t: None)
    seen = {}

    def research(s_, recent, slug, theme=None, minutes=None, brief=None):
        seen["theme"], seen["brief"] = theme, brief
        return {"theme": theme, "angle": brief["text"], "keywords": []}, "local"

    def write_script(concept_, minutes, s_, slug):
        seen["clips"] = s_.scenic_clips_count
        raise RuntimeError("pytest: stop after the script")
    monkeypatch.setattr(director, "research", research)
    monkeypatch.setattr(director, "write_script", write_script)
    r = pipeline.run_one(minutes=60, s=s, brief={"text": "Thunderstorm over a mountain cabin", "clips": 30})
    assert r.state == "failed"
    assert seen["theme"] == "heavy_rain_thunder" and seen["clips"] == 30
    assert seen["brief"]["text"] == "Thunderstorm over a mountain cabin"
    saved = json.loads((r.out_dir / "plan.json").read_text(encoding="utf-8"))
    assert saved["concept"]["custom"]["clips"] == 30                   # a resume keeps the brief
    assert ms.MeditationSettings().scenic_clips_count == 20            # the saved settings are unchanged


def test_cli_passes_the_custom_theme(monkeypatch):
    from meditation import __main__ as cli, pipeline
    got = {}
    monkeypatch.setattr(pipeline, "run", lambda **kw: got.update(kw) or [])
    cli.main(["run", "--custom-theme", "Snowy Lofoten harbour", "--mood", "night", "--clips", "16"])
    assert got["brief"] == {"text": "Snowy Lofoten harbour", "mood": "night", "purpose": "", "clips": 16}
    with pytest.raises(SystemExit):
        cli.main(["run", "--custom-theme", "x", "--clips", "99"])


def test_run_route_validates_and_forwards_the_brief(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import runcontrol
    from web import meditation as wm
    started = []

    async def fake_task(count, minutes, theme, dry_run, brief=None):
        started.append(brief)
    monkeypatch.setattr(wm, "_run_task", fake_task)
    monkeypatch.setattr(runcontrol, "lock_holder", lambda f: None)
    monkeypatch.setitem(wm._proc, "running", False)
    app = FastAPI()
    app.include_router(wm.router)
    c = TestClient(app)
    bad = c.post("/api/meditation/run", json={"custom_theme": "x", "clips": 2})
    assert bad.status_code == 400 and "clips" in bad.json()["error"]
    monkeypatch.setitem(wm._proc, "running", False)
    ok = c.post("/api/meditation/run", json={"custom_theme": "Rainy Kyoto", "mood": "night", "clips": 12})
    assert ok.status_code == 200
    assert started == [{"text": "Rainy Kyoto", "mood": "night", "purpose": "", "clips": 12}]
    monkeypatch.setitem(wm._proc, "running", False)
