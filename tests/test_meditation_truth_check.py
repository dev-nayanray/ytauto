"""SEO truth check: a title / description / tag may only name what the footage and soundtrack really have."""
import pytest

from meditation import seo, seo_score
from meditation.themes import THEMES


@pytest.mark.parametrize("text,visual,audio,bad", [
    ("Northern Lights Sleep Music | 90 Minutes Under the Aurora", "frozen lake, snowfall in forest", "pads", ["aurora"]),
    ("Northern Lights Sleep Music", "aurora borealis over a frozen lake", "pads", []),
    ("Rain on Window with a moonlit lake", "rain on a window", "rain", ["lake", "moon"]),
    ("Crackling fireplace sounds", "wood stove fire flames", "rain wind", ["crackling"]),
    ("Crackling fireplace sounds", "wood stove fire flames", "fire crackling fireplace", []),
    ("Steady rain, no thunder and no birds", "rain on leaves", "rain", []),
    ("Rain without thunder, without any piano", "rain", "rain", []),
    ("Soft piano and rain", "rain", "rain warm ambient pads", ["piano"]),
    ("Ocean waves for sleep", "calm sea at sunset", "", []),
    ("Ocean waves for sleep", "forest", "ocean ocean waves", []),
    ("Ocean waves for sleep", "forest", "rain", ["ocean"]),
    ("Cozy winter cabin with festive lights", "snowy cabin porch lantern", "fire", ["festive lights"]),
])
def test_unsupported_subjects(text, visual, audio, bad):
    got = seo_score.unsupported_subjects(text, visual, audio)
    assert len(got) == len(bad) and all(any(b in g for g in got) for b in bad), got


def test_truth_counts_only_when_the_evidence_is_known():
    meta = {"title": "Aurora over the fjord | 3 Hours", "description": "", "tags": []}
    old = seo_score.score_metadata(meta, {"keywords": ["aurora"]})
    assert next(c for c in old["checks"] if c["id"] == "truthful")["ok"]     # no evidence given: not judged
    new = seo_score.score_metadata(meta, {"keywords": ["aurora"], "evidence_visual": "snowy forest",
                                          "evidence_audio": "wind"})
    t = next(c for c in new["checks"] if c["id"] == "truthful")
    assert not t["ok"] and "aurora" in t["tip"]


def test_audio_used_reflects_the_real_soundtrack():
    th = dict(THEMES["cozy_fireplace"])
    synth = " ".join(seo.audio_used(th, {}))
    assert "crackling fireplace" in synth                           # the studio engine's fire layer
    ai = seo.audio_used(th, {"ai_music": {"generated": ["a.mp3"]},
                             "music_brief": {"style": "harp and strings", "instruments": ["concert harp"]}})
    assert "concert harp" in ai and not any("felt piano" in x for x in ai)   # AI music replaces the synth
    assert seo.audio_used({**th, "audio_used": ["only this"]}) == ["only this"]


def test_seo_context_carries_the_evidence():
    th = dict(THEMES["rain_sleep"], audio_used=["rain"])
    plan = {"place": "Kyoto temple", "footage_seen": ["rain on a temple roof"]}
    ctx = seo.seo_context(th, 60, None, {"keywords": ["rain"]}, plan, {"tags": [], "hashtags": []})
    assert "rain on a temple roof" in ctx["evidence_visual"] and "Kyoto temple" in ctx["evidence_visual"]
    assert ctx["evidence_audio"] == "rain"


def test_an_untrue_title_is_held_even_with_a_passing_score():
    import inspect

    from meditation import pipeline
    src = inspect.getsource(pipeline.run_one)
    assert 'c.get("id") == "truthful"' in src and "doesn't have" in src


def test_search_words_for_things_not_in_the_video_never_become_tags():
    th = dict(THEMES["deep_sleep"], audio_used=["rain"])
    plan = {"footage_seen": ["rain on a dark window", "wet leaves at night"]}
    concept = {"keywords": ["deep sleep rain", "night sky stars", "calm night ocean", "aurora night"]}
    ctx = seo.seo_context(th, 60, None, concept, plan, {"tags": ["ocean waves", "sleep music"], "hashtags": []})
    assert ctx["keywords"] == ["deep sleep rain"]
    meta = seo_score.complete_metadata({"title": "Deep Sleep Rain | 1 Hour", "description": "",
                                        "tags": ["aurora sleep", "rain sounds"]}, ctx)
    assert not any(w in " ".join(meta["tags"]).lower() for w in ("aurora", "ocean", "stars"))
    assert "rain sounds" in meta["tags"] and "sleep music" in meta["tags"]
