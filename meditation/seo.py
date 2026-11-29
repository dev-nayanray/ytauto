"""
Title, description, tags and hashtags for meditation videos.

Template-first (works with no API key at all); when Anthropic is available
the model writes a fresher title + description from the same facts. Every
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


def _llm_rewrite(base: dict, theme: dict, minutes: float, slug: str) -> dict | None:
    try:
        from config import ANTHROPIC_API_KEY, CLAUDE_MODEL
        from cost_tracker import is_anthropic_known_exhausted, log_usage, record_anthropic_failure
    except Exception:
        return None
    if not ANTHROPIC_API_KEY or is_anthropic_known_exhausted():
        return None
    import anthropic
    prompt = (
        "Write YouTube metadata for a faceless meditation music video. Facts:\n"
        f"- theme: {theme['label']} ({theme['purpose']})\n- length: {length_label(minutes)}\n"
        f"- sound: ambient drone{', binaural ' + brainwave_label(theme.get('beat_hz')) if theme.get('beat_hz') else ''}"
        f"{', ' + ', '.join(theme.get('textures') or {})}{', singing bowls' if theme.get('bowls') else ''}\n"
        f"- draft title: {base['title']}\n\n"
        "Rules: title under 90 characters, include the length; a calm 3-4 sentence description; "
        "NO medical or health claims (never say cure, treat, heal a condition, or replace therapy); "
        "no emojis in the title.\n"
        'Return ONLY JSON: {"title": "...", "description": "...", "tags": ["..."]}'
    )
    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        msg = client.messages.create(model=CLAUDE_MODEL, max_tokens=600,
                                     messages=[{"role": "user", "content": prompt}])
    except Exception as exc:
        record_anthropic_failure(exc)
        logger.warning(f"Meditation SEO: LLM rewrite failed, using template ({exc})")
        return None
    try:
        log_usage("meditation_seo", CLAUDE_MODEL, msg.usage.input_tokens, msg.usage.output_tokens, slug=slug)
    except Exception:
        pass
    m = re.search(r"\{.*\}", msg.content[0].text, re.S)
    try:
        data = json.loads(m.group()) if m else None
    except Exception:
        data = None
    if not data or not data.get("title"):
        return None
    return data


def build_metadata(theme: dict, minutes: float, settings, slug: str, credits: list[str],
                   library_tracks: list[str], use_llm: bool = True) -> dict:
    import content_policy
    rng = random.Random(slug)
    base = template_metadata(theme, minutes, settings, rng)
    title, intro = base["title"], "\n".join(base["description_lines"])
    tags = list(base["tags"])
    if use_llm:
        llm = _llm_rewrite(base, theme, minutes, slug)
        if llm:
            candidate = f"{llm['title']}\n{llm.get('description', '')}"
            if content_policy.check_text(candidate).ok and length_label(minutes).split()[0] in llm["title"]:
                title = llm["title"].strip()
                intro = (llm.get("description") or intro).strip()
                tags = list(dict.fromkeys([*(t for t in llm.get("tags", []) if isinstance(t, str)), *tags]))
            else:
                logger.info("Meditation SEO: LLM text failed policy/length checks — keeping the template")

    lines = [intro, ""]
    if library_tracks:
        lines.append("Music:")
        lines += [f"• {re.sub(r'[_-]+', ' ', t.rsplit('.', 1)[0])}" for t in library_tracks]
        lines.append("")
    lines.append(f"Ambient soundscape composed for {settings.channel_name}.")
    if credits:
        lines += ["", "Photos provided by Pexels (https://www.pexels.com):"]
        lines += [f"• {c}" for c in credits[:40]]
    lines += ["", "This video is for relaxation only and is not a medical treatment. "
                  "Do not listen while driving or operating machinery.", "", " ".join(base["hashtags"])]
    return {"title": title, "description": "\n".join(lines), "tags": tags, "hashtags": base["hashtags"],
            "theme": theme["label"], "minutes": minutes}
