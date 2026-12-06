"""Phase 4 of the meditation quality overhaul: per-video SEO score and the repair to 100."""
from meditation import seo_score as ss

CTX = {"keywords": ["deep sleep music", "snowfall sounds", "winter night ambience", "sleep music 3 hours"],
       "theme_label": "Deep Sleep", "length_text": "3 Hours", "recent_titles": [],
       "on_screen": ["glowing lanterns in falling snow at night", "frozen lake at dawn",
                     "snow covered pines under a full moon", "aerial view of a snowy village with warm windows",
                     "snowflakes drifting past a street lamp", "quiet mountain cabin in a blizzard",
                     "frosted branches against a blue night sky", "slow pan over a sleeping alpine valley"],
       "sound_line": "a warm ambient pad, soft wind and gentle falling-snow texture, with a subtle 2 Hz "
                     "delta binaural layer for headphones; no sudden sounds, no voices and no mid-video ads "
                     "breaking the calm.",
       "uses": ["sleep", "relaxation"], "playlist": "Deep Sleep",
       "extra_tags": ["sleep music", "relaxing music", "calm music", "ambient music", "snow sounds",
                      "winter ambience", "music for sleeping", "fall asleep fast", "night ambience",
                      "peaceful music", "sleep sounds", "soothing music", "bedtime music", "insomnia music",
                      "8 hours sleep music", "dark screen sleep", "christmas ambience", "cozy winter night"],
       "hashtags": ["#sleepmusic", "#deepsleep", "#relaxingmusic"]}

GOOD_DESC = ("Deep sleep music for a quiet winter night: three hours of snowfall over a lantern-lit lane. "
             + "Calm, slow and steady. " * 70
             + "\n\nChapters:\n0:00 Lanterns in the snow\n1:00:00 Frozen lake\n2:00:00 Stillness\n\n"
               "#sleepmusic #deepsleep #relaxingmusic")


def _good_meta():
    return {"title": "Deep Sleep Music with Gentle Snowfall at Night | 3 Hours",
            "description": GOOD_DESC,
            "tags": ss.fit_tags(["deep sleep music"], CTX["keywords"] + CTX["extra_tags"]),
            "playlist": "Deep Sleep"}


def test_a_complete_video_scores_100():
    r = ss.score_metadata(_good_meta(), CTX)
    assert r["score"] == 100, [c for c in r["checks"] if not c["ok"]]
    assert r["grade"] == "A" and sum(c["max"] for c in r["checks"]) == 100


def test_each_missing_rule_costs_its_points_with_a_tip():
    meta = _good_meta()
    meta["title"] = "Snowfall | 90 Minutes 4K HDR"
    meta["playlist"] = ""
    r = ss.score_metadata(meta, CTX)
    failed = {c["id"]: c for c in r["checks"] if not c["ok"]}
    assert {"title_length", "title_keyword", "title_length_text", "playlist", "truthful"} <= set(failed)
    assert "HDR" in failed["truthful"]["tip"] and "3 Hours" in failed["title_length_text"]["tip"]
    assert r["score"] == 100 - sum(c["max"] for c in failed.values())


def test_a_title_like_an_earlier_one_loses_the_uniqueness_points():
    ctx = dict(CTX, recent_titles=["Deep Sleep Music with Gentle Snowfall at Night | 2 Hours"])
    r = ss.score_metadata(_good_meta(), ctx)
    assert not next(c for c in r["checks"] if c["id"] == "title_unique")["ok"]


def test_tag_budget_counts_like_youtube_and_is_never_exceeded():
    assert ss.tag_chars(["a b", "c"]) == len("a b") + 2 + 1 + 1
    tags = ss.fit_tags([], [f"tag number {i}" for i in range(100)])
    assert ss.tag_chars(tags) <= ss.TAGS_MAX_CHARS
    assert ss.fit_tags(["Sleep", "sleep", "<bad>"], []) == ["Sleep"]


def test_complete_metadata_repairs_everything_but_a_too_short_description():
    weak = {"title": "Winter Night 4K HDR", "description": "Relax with snow.", "tags": ["snow"], "playlist": ""}
    plan_chapters = "\n\nChapters:\n0:00 Lanterns\n1:00:00 Lake\n2:00:00 Stillness"
    weak["description"] += plan_chapters
    fixed = ss.complete_metadata(weak, CTX)
    r = ss.score_metadata(fixed, CTX)
    # a 16-character draft cannot honestly become 1500 characters from known facts: Claude rewrites that
    assert [c["id"] for c in r["checks"] if not c["ok"]] == ["desc_length"]
    assert "HDR" not in fixed["title"] and fixed["title"].endswith("3 Hours")
    assert ss.TITLE_MIN <= len(fixed["title"]) <= ss.TITLE_MAX
    assert "Glowing lanterns in falling snow at night" in fixed["description"]
    assert fixed["playlist"] == "Deep Sleep"


def test_a_normal_claude_draft_is_completed_to_100():
    draft = {"title": "Snowfall at Night for Deep Sleep Music | 3 Hours",
             "description": "Deep sleep music with snow falling softly over a lantern-lit lane. " + "Rest well. " * 60
             + "\n\nChapters:\n0:00 Lanterns\n1:00:00 Lake\n2:00:00 Stillness",
             "tags": ["snow"], "playlist": ""}
    fixed = ss.complete_metadata(draft, CTX)
    r = ss.score_metadata(fixed, CTX)
    assert r["score"] == 100, [c for c in r["checks"] if not c["ok"]]


def test_complete_metadata_never_invents_chapters():
    fixed = ss.complete_metadata({"title": "t", "description": "d", "tags": []}, CTX)
    assert not next(c for c in ss.score_metadata(fixed, CTX)["checks"] if c["id"] == "chapters")["ok"]


def test_long_titles_are_trimmed_but_keep_the_length():
    t = ss._fix_title("Deep Sleep Music " + "very calm and quiet " * 8 + "| 3 Hours", "deep sleep music", "3 Hours")
    assert len(t) <= ss.TITLE_MAX and t.endswith("| 3 Hours")


def test_too_many_hashtags_are_cut_to_five():
    meta = _good_meta()
    meta["description"] += " #a #b #c #d"
    fixed = ss.complete_metadata(meta, CTX)
    assert len(ss._hashtags(fixed["description"])) == 5


# ── wired into the pipeline's metadata ──────────────────────────────────────────

def _settings(tmp_path):
    from meditation import settings as ms
    st = ms.MeditationSettings()
    st.output_dir = str(tmp_path / "out")
    return st


PLAN = {"place": "Alpine village", "format_style": "scenic_film",
        "chapters": [{"minute": 0, "title": "Lanterns"}, {"minute": 60, "title": "Frozen lake"},
                     {"minute": 120, "title": "Stillness"}],
        "footage_seen": ["glowing lanterns in falling snow at night", "frozen lake at dawn"]}
CONCEPT = {"theme": "deep_sleep", "keywords": ["deep sleep music", "snowfall sounds for sleep"]}


def test_build_metadata_saves_a_score_and_its_checks(tmp_path):
    from meditation import seo as med_seo
    from meditation.themes import THEMES
    meta = med_seo.build_metadata(THEMES["deep_sleep"], 180, _settings(tmp_path), "med_s", ["Video by A on Pexels"],
                                  [], use_llm=False, concept=CONCEPT, plan=PLAN)
    assert 0 <= meta["seo_score"] <= 100 and len(meta["seo_checks"]) == 12
    assert "3 Hours" in meta["title"] and meta["playlist"]
    assert ss.tag_chars(meta["tags"]) <= ss.TAGS_MAX_CHARS
    assert "0:00 Lanterns" in meta["description"]


def test_claude_repair_is_used_when_it_scores_higher(tmp_path, monkeypatch):
    from meditation import director, seo as med_seo
    from meditation.themes import THEMES
    asked = []

    def repair(meta, failed, facts, s, slug):
        asked.append(([c["id"] for c in failed], facts))
        return {"title": "Deep Sleep Music with Snowfall over an Alpine Village at Night | 3 Hours",
                "description": "Deep sleep music for a snowy alpine night. " + "Soft lantern light and falling snow. " * 40,
                "tags": ["deep sleep music", "snowfall sounds for sleep"] + [f"winter sleep idea {i}" for i in range(30)]}

    monkeypatch.setattr(director, "repair_seo", repair)
    monkeypatch.setattr(med_seo, "_llm_rewrite", lambda *a, **k: {
        "title": "Snow", "description": "Snow.", "tags": ["snow"]})
    meta = med_seo.build_metadata(THEMES["deep_sleep"], 180, _settings(tmp_path), "med_r", [], [], use_llm=True,
                                  concept=CONCEPT, plan=PLAN)
    assert asked and asked[0][1]["place"] == "Alpine village"
    assert meta["seo_score"] == 100, [c for c in meta["seo_checks"] if not c["ok"]]
    assert meta["title"].startswith("Deep Sleep Music with Snowfall") and "0:00 Lanterns" in meta["description"]


def test_a_low_seo_score_holds_the_upload(tmp_path, monkeypatch):
    from meditation import settings as ms
    s = ms.MeditationSettings()
    assert s.min_seo_score == 90 and not s.validate()
    s.min_seo_score = 101
    assert any("min_seo_score" in p for p in s.validate())


def test_rescore_video_repairs_an_existing_video(tmp_path):
    import json as _json
    from meditation import seo as med_seo
    d = tmp_path / "med_old"
    (d / "work" / "footage").mkdir(parents=True)
    (d / "work" / "footage" / "choices.json").write_text(_json.dumps(
        {"0": {"page": "https://www.pexels.com/video/frozen-lake-at-dawn-1/"}}), encoding="utf-8")
    (d / "plan.json").write_text(_json.dumps({"concept": {"theme": "deep_sleep", "keywords": ["deep sleep music"]},
                                              "plan": {"chapters": []}, "minutes": 90}), encoding="utf-8")
    (d / "manifest.json").write_text(_json.dumps({"theme": "deep_sleep", "minutes": 90}), encoding="utf-8")
    (d / "seo.json").write_text(_json.dumps({
        "title": "Moonlit Lake 4K HDR - Deep Sleep | 90 Minutes",
        "description": "Calm.\n\nChapters:\n0:00 A\n30:00 B\n60:00 C\n\nAmbient soundscape composed for X.",
        "tags": ["x"]}), encoding="utf-8")
    res = med_seo.rescore_video(d, _settings(tmp_path), use_llm=False)
    saved = _json.loads((d / "seo.json").read_text(encoding="utf-8"))
    assert res["after"] > res["before"] and saved["seo_score"] == res["after"]
    assert "HDR" not in saved["title"] and "90 Minutes" in saved["title"]
    assert "0:00 A" in saved["description"] and "Frozen lake at dawn" in saved["description"]
