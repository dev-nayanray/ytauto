"""Phase 1 of the meditation quality overhaul: varied, reviewed scripts and truthful SEO facts."""
import json

import pytest

from meditation import director
from meditation import footage
from meditation import settings as ms


@pytest.fixture
def s(tmp_path):
    st = ms.MeditationSettings()
    st.output_dir = str(tmp_path / "out")
    return st


def _video(root, name, title, place, thumb, chapters, shots, angle):
    d = root / name
    d.mkdir(parents=True)
    plan = {"place": place, "thumbnail_text": thumb,
            "chapters": [{"minute": i * 10, "title": c} for i, c in enumerate(chapters)],
            "scenes": [{"scene": "moonlit_lake", "shot": sh} for sh in shots]}
    (d / "plan.json").write_text(json.dumps({"concept": {"angle": angle}, "plan": plan}), encoding="utf-8")
    (d / "seo.json").write_text(json.dumps({"title": title}), encoding="utf-8")


def _script(place="Lofoten village", shots=("aerial over red cabins at blue hour", "snow on a quiet harbour")):
    return {
        "place": place, "title_idea": "Lofoten Snowfall",
        "scenes": [{"scene": "moonlit_lake", "variant": "midnight_blue", "minutes_on_screen": 2,
                    "shot": sh, "footage_query": "snowy harbour night"} for sh in shots],
        "music": {"base_hz": 110, "chord": [0, 7, 12], "beat_hz": 2, "rain": 0, "ocean": 0, "wind": 0.2,
                  "stream": 0, "bowls_per_minute": 0},
        "thumbnail_text": "SNOWY HARBOUR", "thumbnail_sub": "Fall asleep fast",
        "chapters": [{"minute": 0, "title": "Blue hour harbour"}, {"minute": 20, "title": "Snow on the boats"},
                     {"minute": 40, "title": "Lights go out"}],
        "creative_notes": "x",
    }


def test_recent_creative_and_variety_brief_list_what_was_already_used(s):
    _video(s.out_root, "med_1", "Moonlit Lake 4K | 90 Minutes", "Lake Bled", "MOONLIT LAKE",
           ["Lake at dusk", "Stars", "Stillness"], ["still lake at night"], "moonlit lake sleep")
    used = director.recent_creative(s.out_root)
    assert used["titles"] == ["Moonlit Lake 4K | 90 Minutes"]
    assert used["places"] == ["Lake Bled"] and used["thumbnail_text"] == ["MOONLIT LAKE"]
    assert "Lake at dusk" in used["chapters"] and used["shots"] == ["still lake at night"]
    brief = director.variety_brief(s.out_root)
    assert "ALREADY USED" in brief and "Lake Bled" in brief and "MOONLIT LAKE" in brief


def test_variety_brief_without_history_is_safe(tmp_path):
    assert "first videos" in director.variety_brief(tmp_path / "missing")
    assert "first videos" in director.variety_brief(None)


def test_clean_script_keeps_place_shot_and_title_idea(s):
    plan = director.clean_script(_script(), {"theme": "deep_sleep"}, 60, s)
    assert plan["place"] == "Lofoten village" and plan["title_idea"] == "Lofoten Snowfall"
    assert plan["scenes"][0]["shot"] == "aerial over red cabins at blue hour"


def _fake_ask(answers, prompts):
    def ask(s_, schema, prompt, slug, stage, web_search=False, effort="medium"):
        prompts.append((stage, prompt, effort))
        return answers[stage].pop(0) if answers.get(stage) else None
    return ask


def test_a_good_script_is_kept_after_review(s, monkeypatch):
    prompts = []
    monkeypatch.setattr(director, "_ask", _fake_ask(
        {"script": [_script()], "script_review": [{"score": 92, "problems": [], "fix_brief": ""}]}, prompts))
    plan, by = director.write_script({"theme": "deep_sleep", "angle": "x"}, 60, s, "t")
    assert by == "claude" and plan["review"] == {"score": 92, "problems": [], "rewrites": 0}
    assert [p[0] for p in prompts] == ["script", "script_review"]
    assert prompts[0][2] == "high"                       # the script is written at high effort
    assert "ALREADY USED" in prompts[0][1] or "first videos" in prompts[0][1]


def test_a_weak_script_is_rewritten_with_the_editors_notes(s, monkeypatch):
    prompts = []
    better = _script(place="Kyoto temple garden", shots=("rain on moss stones", "temple roof in rain"))
    monkeypatch.setattr(director, "_ask", _fake_ask({
        "script": [_script(), better],
        "script_review": [{"score": 60, "problems": ["generic chapters"], "fix_brief": "name the places"},
                          {"score": 90, "problems": [], "fix_brief": ""}]}, prompts))
    plan, _ = director.write_script({"theme": "deep_sleep", "angle": "x"}, 60, s, "t")
    assert plan["place"] == "Kyoto temple garden"
    assert plan["review"]["score"] == 90 and plan["review"]["first_score"] == 60
    rewrite_prompt = [p for p in prompts if p[0] == "script"][1][1]
    assert "60/100" in rewrite_prompt and "generic chapters" in rewrite_prompt and "name the places" in rewrite_prompt


def test_a_worse_rewrite_is_thrown_away(s, monkeypatch):
    monkeypatch.setattr(director, "_ask", _fake_ask({
        "script": [_script(), _script(place="Somewhere worse")],
        "script_review": [{"score": 70, "problems": ["a"], "fix_brief": "b"},
                          {"score": 50, "problems": ["c"], "fix_brief": "d"}]}, []))
    plan, _ = director.write_script({"theme": "deep_sleep", "angle": "x"}, 60, s, "t")
    assert plan["place"] == "Lofoten village" and plan["review"]["score"] == 70


def test_review_failure_keeps_the_script(s, monkeypatch):
    monkeypatch.setattr(director, "_ask", _fake_ask({"script": [_script()]}, []))
    plan, by = director.write_script({"theme": "deep_sleep", "angle": "x"}, 60, s, "t")
    assert by == "claude" and plan["place"] == "Lofoten village" and "review" not in plan


def test_local_script_chapter_names_vary_between_videos(s):
    names = {tuple(c["title"] for c in director.local_script({"theme": "deep_sleep"}, 90, s, f"seed{i}")["chapters"])
             for i in range(6)}
    assert len(names) > 1


def test_on_screen_prefers_real_footage_then_shots_and_never_backup_scene_names():
    plan = {"scenes": [{"scene": "moonlit_lake", "shot": "snowy village aerial at night"}]}
    assert director.on_screen(plan) == ["snowy village aerial at night"]
    plan["footage_seen"] = ["glowing lanterns in falling snow at night"]
    assert director.on_screen(plan) == ["glowing lanterns in falling snow at night"]
    animated = {"visual": "animated", "scenes": [{"scene": "moonlit_lake", "shot": "snowy village"}]}
    assert director.on_screen(animated) == ["moonlit lake"]


def test_describe_choice_uses_the_stock_page_title(tmp_path):
    c = {"page": "https://www.pexels.com/video/glowing-lanterns-in-falling-snow-at-night-35769381/",
         "query": "lantern lit snowy lane"}
    assert footage.describe_choice(c) == "glowing lanterns in falling snow at night"
    assert footage.describe_choice({"page": "", "query": "snowy lane"}) == "snowy lane"
    fdir = tmp_path / "footage"
    fdir.mkdir()
    (fdir / "choices.json").write_text(json.dumps({
        "1": {"page": "https://www.pexels.com/video/frozen-lake-at-dawn-1/"}, "0": c, "_meta": {"x": 1},
        "2": {"page": "https://www.pexels.com/video/frozen-lake-at-dawn-1/"}}), encoding="utf-8")
    assert footage.chosen_descriptions(tmp_path) == ["glowing lanterns in falling snow at night", "frozen lake at dawn"]
    assert footage.chosen_descriptions(tmp_path / "none") == []


def test_seo_prompt_describes_real_footage_not_backup_scene_names(s, monkeypatch):
    prompts = []
    monkeypatch.setattr(director, "_ask", _fake_ask({"seo": [{"title": "t", "description": "d", "tags": []}]},
                                                    prompts))
    plan = {"format_style": "scenic_film", "place": "Alpine village",
            "scenes": [{"scene": "moonlit_lake", "shot": "x"}],
            "footage_seen": ["glowing lanterns in falling snow at night"]}
    director.write_seo({"title": "draft"}, {"label": "Deep Sleep", "purpose": "sleep"}, 90, "t", s=s,
                       concept={"theme": "deep_sleep"}, plan=plan, length_text="90 Minutes")
    prompt = prompts[0][1]
    assert "glowing lanterns in falling snow at night" in prompt and "Alpine village" in prompt
    assert "moonlit lake" not in prompt.lower()
