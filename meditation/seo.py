"""
Title, description, tags and hashtags for meditation videos.

Template-first (works with no API key at all); when the Claude API is
available, Claude writes the title, description and tags from the video's
concept, scenes and sound (meditation/director.py). Chapters from the script
are added to the description. Every
result is checked against content_policy (no "cures anxiety"-style medical
claims) and falls back to the template if it fails.
"""
from __future__ import annotations

import json
import logging
import random
import re

logger = logging.getLogger(__name__)

_BRAINWAVE = [(4, "Delta Waves"), (8, "Theta Waves"), (12, "Alpha Waves"), (16, "Beta Waves")]


def length_label(minutes: float) -> str:
    m = int(round(minutes))
    if m % 60 == 0:
        h = m // 60
        return f"{h} Hour" if h == 1 else f"{h} Hours"
    return f"{m} Minutes"


def brainwave_label(beat_hz: float | None) -> str:
    if not beat_hz:
        return ""
    return next(label for limit, label in _BRAINWAVE if beat_hz < limit or limit == 16)


def template_metadata(theme: dict, minutes: float, settings, rng: random.Random) -> dict:
    hook = rng.choice(theme["title_hooks"])
    wave = brainwave_label(theme.get("beat_hz")) if settings.binaural else ""
    title = f"{hook} | {length_label(minutes)} {theme['label']}"
    if wave and len(title) + len(wave) + 3 <= 95:
        title += f" • {wave}"
    purpose_line = {
        "sleep": "Let go of the day and drift into deep, restful sleep.",
        "relaxation": "Slow down, breathe and let your body relax.",
        "meditation": "Settle into stillness and deepen your meditation practice.",
        "focus": "Calm, steady background sound for studying, reading and deep work.",
    }.get(theme["purpose"], "Relax and breathe.")
    desc = [
        f"{theme['label']} — {length_label(minutes).lower()} of calm, uninterrupted ambient sound. {purpose_line}",
        "",
        "How to use: find a comfortable position, lower the volume and let the sound fade into the background.",
    ]
    if wave:
        desc.append(f"This track includes a gentle binaural beat ({wave.lower()}) — use headphones for the full effect.")
    tags = [theme["label"].lower(), "meditation music", "relaxing music", "ambient music",
            f"{length_label(minutes).lower()} {theme['purpose']} music", theme["purpose"] + " music",
            "calm music", "stress relief music", "no ads in the middle"]
    if wave:
        tags.append(wave.lower())
    if theme["purpose"] == "sleep":
        tags += ["sleep music", "deep sleep", "fall asleep fast", "insomnia relief music"]
    if theme["purpose"] == "focus":
        tags += ["study music", "focus music", "concentration music"]
    if theme.get("bowls"):
        tags += ["singing bowls", "tibetan bowls"]
    for tex in theme.get("textures") or {}:
        tags.append({"rain": "rain sounds", "ocean": "ocean waves", "wind": "wind sounds",
                     "stream": "water sounds"}[tex])
    hashtags = ["#meditation", "#relaxingmusic",
                {"sleep": "#sleepmusic", "focus": "#studymusic"}.get(theme["purpose"], "#calmmusic")]
    return {"title": title, "description_lines": desc, "tags": tags, "hashtags": hashtags}


def _llm_rewrite(base: dict, theme: dict, minutes: float, slug: str, s=None, concept: dict | None = None,
                 plan: dict | None = None) -> dict | None:
    """Claude writes the title/description/tags (meditation.director.write_seo). None = keep the template."""
    from meditation.director import write_seo
    return write_seo(base, theme, minutes, slug, s=s, concept=concept, plan=plan,
                     length_text=length_label(minutes))


def chapter_lines(chapters: list[dict]) -> list[str]:
    """YouTube chapter lines ("0:00 Settle in"); needs at least 3, the first at 0:00."""
    if len(chapters or []) < 3:
        return []
    out = []
    for c in chapters:
        m = int(c["minute"])
        out.append(f"{m // 60}:{m % 60:02d}:00 {c['title']}" if m >= 60 else f"{m}:00 {c['title']}")
    return out


def build_metadata(theme: dict, minutes: float, settings, slug: str, credits: list[str],
                   library_tracks: list[str], use_llm: bool = True, concept: dict | None = None,
                   plan: dict | None = None, sfx_stems: list[str] | None = None,
                   quran_pkg=None) -> dict:
    import content_policy
    rng = random.Random(slug)
    if quran_pkg is not None:
        title = f"{quran_pkg.surah_name} ({quran_pkg.surah_english}) | {quran_pkg.reciter_name} | {length_label(minutes)}"
        if len(title) > 95:
            title = f"{quran_pkg.surah_name} - {quran_pkg.reciter_name} | {length_label(minutes)}"
        intro = (
            f"Peaceful Quran recitation of {quran_pkg.surah_name} ({quran_pkg.surah_english}) "
            f"recited by {quran_pkg.reciter_name}, with synchronized Arabic Uthmani text and English translation. "
            f"Listen for reflection, tranquility, and peaceful rest."
        )
        tags = [
            quran_pkg.surah_name.lower(), quran_pkg.reciter_name.lower(), "quran recitation",
            "peaceful quran", "quran with english translation", "quran tilawat",
            "beautiful quran recitation", "soothing quran", "quran for peace",
        ]
        hashtags = ["#quran", "#quranrecitation", f"#{re.sub(r'[^a-z0-9]', '', quran_pkg.surah_name.lower())}"]
        lines = [intro, "", f"Surah: {quran_pkg.surah_name} (Chapter {quran_pkg.surah_number})",
                 f"Reciter: {quran_pkg.reciter_name}", f"Ayahs: {quran_pkg.ayah_count}"]
        if credits:
            lines += ["", "Credits:"] + [f"• {c}" for c in credits[:40]]
        lines += ["", " ".join(hashtags)]
        return {
            "title": title, "description": "\n".join(lines), "tags": tags, "hashtags": hashtags,
            "theme": theme["label"], "minutes": minutes, "written_by": "quran",
            "playlist": theme.get("playlist") or "Quran Recitation",
            "format_style": "quran_recitation",
        }

    base = template_metadata(theme, minutes, settings, rng)
    title, intro = base["title"], "\n".join(base["description_lines"])
    tags = list(base["tags"])
    if use_llm:
        llm = _llm_rewrite(base, theme, minutes, slug, s=settings, concept=concept, plan=plan)
        if llm:
            candidate = f"{llm['title']}\n{llm.get('description', '')}"
            if content_policy.check_text(candidate).ok and length_label(minutes).split()[0] in llm["title"]:
                title = llm["title"].strip()
                intro = (llm.get("description") or intro).strip()
                tags = list(dict.fromkeys([*(t for t in llm.get("tags", []) if isinstance(t, str)), *tags]))
            else:
                logger.info("Meditation SEO: LLM text failed policy/length checks — keeping the template")

    written_by = "claude" if title != base["title"] else "template"
    try:
        import channels
        prof = channels.load_profile("meditation")
    except Exception:
        prof = {}
    if prof.get("keywords"):
        tags += [k for k in prof["keywords"] if k.lower() not in {t.lower() for t in tags}][:8]

    def describe(intro_text: str) -> str:
        lines = [intro_text, ""]
        chap = chapter_lines((plan or {}).get("chapters") or [])
        if chap:
            lines += ["Chapters:", *chap, ""]
        if library_tracks:
            lines.append("Music:")
            lines += [f"• {re.sub(r'[_-]+', ' ', t.rsplit('.', 1)[0])}" for t in library_tracks]
            lines.append("")
        if sfx_stems:
            lines.append("Natural Soundscapes: " + ", ".join(st.replace("_", " ") for st in sfx_stems))
            lines.append("")
        lines.append(f"Ambient soundscape composed for {settings.channel_name}.")
        if prof.get("links"):
            lines += [""] + [f"• {ln}" for ln in prof["links"][:6]]
        if credits:
            kind = "Footage" if any(c.startswith("Video by") for c in credits) else "Photos"
            lines += ["", f"{kind} credits:"]
            lines += [f"• {c}" for c in credits[:40]]
        lines += ["", "This video is for relaxation only and is not a medical treatment. "
                      "Do not listen while driving or operating machinery.", "", " ".join(base["hashtags"])]
        return "\n".join(lines)

    meta = {
        "title": title, "description": describe(intro), "tags": tags, "hashtags": base["hashtags"],
        "theme": theme["label"], "minutes": minutes, "written_by": written_by,
        "playlist": theme.get("playlist") or "",
        "format_style": (plan or {}).get("format_style") or theme.get("format_style") or "deep_sleep_music",
    }
    return optimize(meta, intro, describe, theme, minutes, settings, slug, concept, plan, base, use_llm)


_BODY_MARKERS = ("\nChapters:", "\nMusic:", "\nNatural Soundscapes:", "\nAmbient soundscape composed")


def rescore_video(out_dir, settings, use_llm: bool = True) -> dict:
    """
    Score an existing video's seo.json and bring it to 100 the same way a new video is (repair from its
    real facts; Claude only when *use_llm*). Saves seo.json and returns {"before", "after", "title"}.
    """
    from pathlib import Path

    from jsonio import atomic_write_json, read_json
    from meditation import footage as med_footage
    from meditation.themes import THEMES
    out_dir = Path(out_dir)
    meta = read_json(out_dir / "seo.json", default=None)
    if not meta or not meta.get("title"):
        raise ValueError("this video has no SEO metadata yet")
    saved = read_json(out_dir / "plan.json", default={}) or {}
    man = read_json(out_dir / "manifest.json", default={}) or {}
    concept = saved.get("concept") or {}
    plan = dict(saved.get("plan") or {})
    if not plan.get("footage_seen"):
        plan["footage_seen"] = med_footage.chosen_descriptions(out_dir / "work")
    theme = THEMES.get(man.get("theme") or concept.get("theme") or "") or THEMES["deep_sleep"]
    if plan.get("music") and concept.get("theme") in THEMES:
        from meditation.director import sound_recipe
        theme = sound_recipe(concept, plan)            # the sound this video was really made with
    theme = dict(theme, audio_used=audio_used(theme, man))
    minutes = float(man.get("minutes") or meta.get("minutes") or saved.get("minutes") or 60)
    desc = str(meta.get("description") or "")
    cut = min((i for i in (desc.find(m) for m in _BODY_MARKERS) if i > 0), default=len(desc))
    intro, rest = desc[:cut].strip(), desc[cut:].strip()

    def describe(intro_text: str) -> str:
        return intro_text.strip() + ("\n\n" + rest if rest else "")

    from meditation import seo_score
    base = template_metadata(theme, minutes, settings, random.Random(out_dir.name))
    before = seo_score.score_metadata(meta, seo_context(theme, minutes, settings, concept, plan, base))["score"]
    new = optimize(dict(meta), intro, describe, theme, minutes, settings, out_dir.name, concept, plan, base, use_llm,
                   own_titles=[meta.get("title") or ""])
    atomic_write_json(out_dir / "seo.json", new)
    return {"before": before, "after": new["seo_score"], "title": new["title"]}


def audio_used(theme: dict, manifest: dict | None = None) -> list[str]:
    """Everything the soundtrack really contains: nature layers (synth or real), real SFX stems, the
    built-in instruments, AI music instruments and library categories. *manifest*: a finished video's
    manifest.json (else the pipeline's theme["audio_used"] or what the theme itself produces)."""
    if manifest is None and theme.get("audio_used") is not None:
        return list(theme["audio_used"])
    from meditation import music as med_music
    man = manifest or {}
    out = [f"{k} {med_music.LAYER_NAMES.get(k, k)}" for k in med_music.nature_layers(theme)]
    out += [str(st).replace("_", " ") for st in man.get("sfx_stems") or []]
    if theme.get("bowls"):
        out.append("singing bowls")
    ai = man.get("ai_music") or {}
    brief = man.get("music_brief") or theme.get("music_brief") or {}
    if ai.get("generated") or ai.get("reused"):
        out += [brief.get("style", "")] + list(brief.get("instruments") or [])
    lib = [t for t in man.get("library_tracks") or [] if t]
    if lib and man.get("music_provider") == "library":
        out += list(theme.get("music_categories") or []) + lib
    if not (ai.get("generated") or ai.get("reused") or (lib and man.get("music_provider") == "library")):
        out += med_music.built_in_instruments(theme)   # the studio engine plays these
    return [x for x in out if x]


def seo_context(theme: dict, minutes: float, settings, concept: dict | None, plan: dict | None,
                base: dict) -> dict:
    """The facts the SEO score and its repair work from (all of them true for this video)."""
    from meditation.director import on_screen, recent_creative
    textures = list((theme.get("textures") or {}).keys())
    sound = ", ".join(t.replace("_", " ") for t in textures) or "a calm ambient soundscape"
    wave = brainwave_label(theme.get("beat_hz")) if getattr(settings, "binaural", False) else ""
    from meditation import seo_score
    evidence = {"evidence_visual": " ".join([*on_screen(plan), (plan or {}).get("place") or ""]),
                "evidence_audio": " ".join(audio_used(theme))}
    return {
        # a search phrase naming something the video doesn't have ("aurora night") is never used
        "keywords": [k for k in (concept or {}).get("keywords") or []
                     if isinstance(k, str) and seo_score.is_true(k, evidence)],
        **evidence,
        "theme_label": theme["label"], "length_text": length_label(minutes),
        "recent_titles": recent_creative(getattr(settings, "out_root", None))["titles"][-30:],
        "on_screen": on_screen(plan),
        "sound_line": f"{sound}{' with a gentle ' + wave.lower() + ' binaural layer (use headphones)' if wave else ''}; "
                      "steady from start to finish, with no voices and no sudden sounds.",
        "uses": {"sleep": ["falling asleep", "deep rest", "quiet nights"],
                 "focus": ["studying", "reading", "deep work"],
                 "meditation": ["meditation", "breathing practice", "stillness"]}.get(
                     theme.get("purpose", ""), ["relaxing", "unwinding", "stress relief"]),
        "playlist": theme.get("playlist") or theme["label"],
        "hashtags": base.get("hashtags") or [],
        "extra_tags": base.get("tags") or [],
    }


def optimize(meta: dict, intro: str, describe, theme: dict, minutes: float, settings, slug: str,
             concept: dict | None, plan: dict | None, base: dict, use_llm: bool,
             own_titles: list[str] | None = None) -> dict:
    """
    Score the metadata (meditation.seo_score) and bring it to 100: fix what can be fixed from known
    facts, and when rules still fail ask Claude to rewrite the title / intro / tags (twice at most).
    The best-scoring version is kept; its score and checks are saved with it.
    """
    import content_policy
    from meditation import seo_score
    ctx = seo_context(theme, minutes, settings, concept, plan, base)
    if own_titles:                                     # re-scoring: the video's own old title is not "another" one
        ctx["recent_titles"] = [t for t in ctx["recent_titles"] if t not in own_titles]

    def rank(r: dict) -> tuple:                        # a truthful version always beats an untrue one
        return (all(c["ok"] for c in r["checks"] if c["id"] == "truthful"), r["score"])
    best = seo_score.complete_metadata(meta, ctx)
    result = seo_score.score_metadata(best, ctx)
    for _ in range(2 if use_llm else 0):
        if result["score"] >= 100:
            break
        from meditation.director import repair_seo
        failed = [c for c in result["checks"] if not c["ok"]]
        facts = {k: ctx[k] for k in ("keywords", "theme_label", "length_text", "on_screen", "sound_line", "uses")}
        facts["sounds_really_in_the_audio"] = ctx.get("evidence_audio", "")
        facts["place"] = (plan or {}).get("place") or ""
        new = repair_seo(dict(best, intro=intro), failed, facts, settings, slug)
        if not new:
            break
        cand_intro = (new.get("description") or intro).strip()
        cand = dict(best, title=new["title"].strip(), description=describe(cand_intro),
                    tags=list(dict.fromkeys([*new.get("tags", []), *best["tags"]])))
        if not content_policy.check_text(f"{cand['title']}\n{cand['description']}").ok:
            continue
        cand = seo_score.complete_metadata(cand, ctx)
        r = seo_score.score_metadata(cand, ctx)
        if rank(r) > rank(result):
            best, result, intro = cand, r, cand_intro
            best["written_by"] = "claude"
    best["seo_score"] = result["score"]
    best["seo_checks"] = result["checks"]
    return best
