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
    lines = [intro, ""]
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
    try:
        import channels
        prof = channels.load_profile("meditation")
    except Exception:
        prof = {}
    if prof.get("links"):
        lines += [""] + [f"• {ln}" for ln in prof["links"][:6]]
    if prof.get("keywords"):
        tags += [k for k in prof["keywords"] if k.lower() not in {t.lower() for t in tags}][:8]
    if credits:
        kind = "Footage" if any(c.startswith("Video by") for c in credits) else "Photos"
        lines += ["", f"{kind} credits:"]
        lines += [f"• {c}" for c in credits[:40]]
    lines += ["", "This video is for relaxation only and is not a medical treatment. "
                  "Do not listen while driving or operating machinery.", "", " ".join(base["hashtags"])]
    return {
        "title": title, "description": "\n".join(lines), "tags": tags, "hashtags": base["hashtags"],
        "theme": theme["label"], "minutes": minutes, "written_by": written_by,
        "playlist": theme.get("playlist") or "",
        "format_style": (plan or {}).get("format_style") or theme.get("format_style") or "deep_sleep_music",
    }
