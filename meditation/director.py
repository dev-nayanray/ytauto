"""
Claude as the creative director of every meditation video.

  research()  – picks today's video: theme, angle, audience, keywords. Claude
                sees the channel's recent videos (so it avoids repeats) and,
                when allowed, uses the web search tool to check what calm /
                sleep / meditation content is trending right now. YouTube's
                most-viewed recent meditation titles are added when
                YOUTUBE_API_KEY is set.
  write_script() – turns the concept into a production script: which animated
                scenes and colour variants, in what order and for how long; the
                music recipe (root note, chord, binaural beat, textures, singing
                bowls); thumbnail text; YouTube chapters.
  write_seo()  – title, description and tags for the finished video.

Every call uses structured outputs (a JSON schema), so the answer is always
parseable, and every value is clamped/validated before the renderer sees it.
Without an API key, or if a call fails, a local planner produces the same
shapes, so a video is never blocked by the API. Each result records who made
it ("claude" or "local") and that is shown on the dashboard.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
from datetime import datetime, timedelta, timezone

from meditation.scenes import SCENE_INFO, VARIANTS
from meditation.themes import THEMES, pick_theme

logger = logging.getLogger("meditation.director")

BETAS = ["server-side-fallback-2026-07-01"]

# Which scenes suit which theme when Claude isn't available.
THEME_SCENES: dict[str, list[str]] = {
    "deep_sleep": ["moonlit_lake", "aurora", "cosmic", "rain_window"],
    "rain_sleep": ["rain_window", "misty_forest", "moonlit_lake"],
    "anxiety_relief": ["sunset_ocean", "lotus_pond", "misty_forest", "moonlit_lake"],
    "tibetan_bowls": ["candle_glow", "cosmic", "misty_forest", "lotus_pond"],
    "ocean_waves": ["sunset_ocean", "moonlit_lake", "aurora"],
    "forest_focus": ["misty_forest", "rain_window", "lotus_pond"],
    "chakra_healing": ["lotus_pond", "cosmic", "aurora", "candle_glow"],
    "heavy_rain_thunder": ["rain_window", "misty_forest"],
    "cozy_fireplace": ["candle_glow", "rain_window"],
    "night_sky": ["cosmic", "aurora", "moonlit_lake"],
    "waterfall_stream": ["misty_forest", "lotus_pond"],
    "scenic_4k": ["sunset_ocean", "misty_forest", "aurora"],
    "healing_frequency": ["lotus_pond", "cosmic", "sunset_ocean"],
    "quran_recitation": ["moonlit_lake", "cosmic", "candle_glow"],
}


def resolve_format_style(theme_key: str, s=None) -> str:
    """Resolve the effective competitor archetype for *theme_key*."""
    forced = getattr(s, "format_style", "auto") if s is not None else "auto"
    if forced and forced != "auto":
        return forced
    th = THEMES.get(theme_key) or {}
    return str(th.get("format_style") or "deep_sleep_music")


def _audio_grounding(s, theme: dict) -> tuple[dict, str]:
    """Inspect real audio/video capabilities so Claude never hallucinates missing instruments/effects."""
    try:
        from meditation.music import available_assets
        assets = available_assets(s, theme)
    except Exception:
        assets = {"music_categories": [], "sfx_stems": [], "has_real_music": False, "has_real_sfx": False,
                  "music_fade_out_minutes": 0, "sleep_dim_minutes": 0, "black_screen_after": 0}
    lines = ["VERIFIED PRODUCTION CAPABILITIES (STRICT — NEVER claim anything not listed here):"]
    if assets.get("music_categories"):
        lines.append(f"- Real music instruments available: {', '.join(assets['music_categories'])}.")
    elif assets.get("ai_music_provider"):
        lines.append(f"- Original AI-composed instrumental music ({assets['ai_music_provider']}).")
    elif assets.get("built_in_instruments"):
        lines.append(f"- Built-in studio instruments (synthesised, royalty-free): "
                     f"{', '.join(assets['built_in_instruments'])}. "
                     "Only these instruments may be named in titles, thumbnails and descriptions.")
    else:
        lines.append("- NO piano, handpan, harp, guitar, or orchestral recordings are loaded. "
                     "Audio is a pure nature soundscape. "
                     "DO NOT mention 'piano', 'handpan', 'harp', 'cello', or 'guitar' in titles, thumbnails, or descriptions!")
    if assets.get("sfx_stems"):
        lines.append(f"- Real field-recording nature stems active: {', '.join(assets['sfx_stems'])}.")
    else:
        layers = assets.get("nature_layers") or list((theme.get("textures") or {}).keys())
        lines.append(f"- Nature sounds (studio layers): {', '.join(layers) if layers else 'none'}. "
                     "DO NOT promise 'crackling fireplace', 'thunder', 'birds' or any other sound that is not listed here.")
    if assets.get("music_fade_out_minutes"):
        lines.append(f"- Music genuinely fades out after {assets['music_fade_out_minutes']} minutes, leaving nature ambience.")
    else:
        lines.append("- Audio remains steady throughout (DO NOT claim music fades out midway).")
    if assets.get("black_screen_after"):
        lines.append(f"- Screen genuinely fades to a dark/black screen after {assets['black_screen_after']} minutes.")
    elif assets.get("sleep_dim_minutes"):
        lines.append(f"- Screen gently dims over the first {assets['sleep_dim_minutes']} minutes for sleeping.")
    else:
        lines.append("- Screen brightness stays steady (DO NOT claim 'black screen' or 'screen dims over time').")
    return assets, "\n".join(lines)

# What the top channels of each niche do (YouTube Data API research, Dec 2026).
NICHE_INSIGHTS = (
    "What works for the top channels in these niches:\n"
    "- Rain (Relaxing White Noise 4.6M subs, The Relaxed Guy 1.6M, Ambient Renders 416K): very long videos "
    "(8-48 h), one clear setting per video (storm outside a window, rain on a cabin, fireplace + night rain); "
    "titles like 'Heavy Rain for Deep Sleep TONIGHT | 10 Hours', '(No Ads)', 'Black Screen'.\n"
    "- Ocean & nature films (Scenic Relaxation 1.8M, Nature Relaxation Films 1.1M, 4K Relaxation Channel 1M, "
    "LoungeV 512K): real 4K filmed landscapes, aerials and waterfalls with calming music or nature sounds; "
    "titles name the place or subject + '4K' ('Iran 4K - Scenic Relaxation Film with Calming Music').\n"
    "- Night sky: '8 HOURS of NIGHTSCAPES (4K) AstroLapse + Relaxing Music for Deep Sleep'.\n"
    "- Deep sleep / frequencies (Soothing Relaxation 12M, Meditative Mind 6.5M, Yellow Brick Cinema 6.5M): "
    "'Ocean Waves & Piano at Sunset', '432Hz ... [No Ads]', 3-12 h, calm benefit wording.\n"
    "Rotate between these proven formats; each video must look and sound clearly different from the last ones."
)

SYSTEM = (
    "You are the creative director of a faceless YouTube channel that publishes long, calm meditation, "
    "sleep and focus videos: real filmed nature footage (or slow animated scenes) with ambient music, "
    "no voice. Your goals are "
    "videos people search for, click, keep playing for the whole length and come back to. Never make "
    "medical or health claims (no 'cure', 'treat', 'heal anxiety/depression/insomnia', no therapy "
    "replacement). Answer only with the requested JSON."
)


# ── Claude plumbing ─────────────────────────────────────────────────────────────

def claude_status(s=None) -> tuple[bool, str]:
    """(usable, reason) — whether the Claude API can be used right now."""
    from config import ANTHROPIC_API_KEY
    if s is not None and not getattr(s, "use_claude", True):
        return False, "Claude disabled in meditation settings"
    if not ANTHROPIC_API_KEY:
        return False, "ANTHROPIC_API_KEY is not set — add it in ⚙ Settings"
    try:
        import ai_guard
        allowed, why = ai_guard.check("meditation_director")
        if not allowed:
            return False, f"switched off: {why}"
    except Exception:
        pass
    try:
        from cost_tracker import is_anthropic_known_exhausted
        if is_anthropic_known_exhausted():
            return False, "Anthropic credit is exhausted"
    except Exception:
        pass
    return True, "ready"


def _ask(s, schema: dict, prompt: str, slug: str, stage: str, web_search: bool = False,
         effort: str = "medium") -> dict | None:
    """One structured-output request. Returns the parsed JSON object, or None on any failure."""
    ok, why = claude_status(s)
    if not ok:
        logger.info(f"Claude {stage}: skipped ({why})")
        return None
    import anthropic
    from config import ANTHROPIC_API_KEY
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    model = getattr(s, "claude_model", "") or "claude-opus-5-5"
    params = dict(
        model=model, max_tokens=16000, system=SYSTEM, betas=BETAS, fallbacks="default",
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    )
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 4}] if web_search else None
    messages: list = [{"role": "user", "content": prompt}]
    try:
        for _ in range(4):                                   # pause_turn continuation for server tools
            kw = dict(params, messages=messages)
            if tools:
                kw["tools"] = tools
            try:
                resp = client.beta.messages.create(**kw)
            except anthropic.BadRequestError as exc:
                if tools:                                    # retry once without web search
                    logger.warning(f"Claude {stage}: web search not accepted ({exc.message}); retrying without it")
                    tools = None
                    continue
                raise
            _log_usage(stage, resp, slug)
            if resp.stop_reason == "pause_turn":
                messages = [messages[0], {"role": "assistant", "content": resp.content}]
                continue
            if resp.stop_reason == "refusal":
                logger.warning(f"Claude {stage}: request declined ({getattr(resp, 'stop_details', None)})")
                return None
            texts = [b.text for b in resp.content if b.type == "text" and b.text.strip()]
            if not texts:
                return None
            return json.loads(texts[-1])
        return None
    except anthropic.AuthenticationError:
        logger.error(f"Claude {stage}: the ANTHROPIC_API_KEY was rejected")
    except anthropic.RateLimitError:
        logger.warning(f"Claude {stage}: rate limited — using the local planner this time")
    except anthropic.APIConnectionError as exc:
        logger.warning(f"Claude {stage}: network error ({exc}) — using the local planner")
    except anthropic.APIStatusError as exc:
        _record_failure(exc)
        logger.warning(f"Claude {stage}: API error {exc.status_code}: {exc.message}")
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning(f"Claude {stage}: unreadable answer ({exc})")
    return None


def _identity() -> str:
    """The meditation channel's identity (Settings → Channel identity), for prompts."""
    try:
        import channels
        brief = channels.profile_brief("meditation")
        return f"Channel identity (stay consistent with it - language, tone, audience):\n{brief}\n\n" if brief else ""
    except Exception:
        return ""


def _log_usage(stage: str, resp, slug: str) -> None:
    try:
        from cost_tracker import log_usage
        log_usage(f"meditation_{stage}", resp.model, resp.usage.input_tokens, resp.usage.output_tokens, slug=slug)
        searches = int(getattr(getattr(resp.usage, "server_tool_use", None), "web_search_requests", 0) or 0)
        if searches:                                    # web search is billed per search ($10 / 1000)
            from cost_tracker import log_fixed_cost
            log_fixed_cost(f"meditation_{stage}_web_search", resp.model, searches * 0.01, slug=slug)
    except Exception:
        pass


def _record_failure(exc) -> None:
    try:
        from cost_tracker import record_anthropic_failure
        record_anthropic_failure(exc)
    except Exception:
        pass


def trend_thumbnails(query: str, limit: int = 4) -> list[bytes]:
    """Thumbnails of the most-viewed long videos for *query* in the last 30 days (needs YOUTUBE_API_KEY)."""
    key = os.environ.get("YOUTUBE_API_KEY", "")
    if not key or not query:
        return []
    import requests
    after = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        r = requests.get("https://www.googleapis.com/youtube/v3/search", timeout=20, params={
            "part": "snippet", "q": query, "type": "video", "order": "viewCount", "publishedAfter": after,
            "maxResults": limit, "videoDuration": "long", "key": key})
        r.raise_for_status()
        urls = [((it.get("snippet") or {}).get("thumbnails") or {}).get("high", {}).get("url")
                for it in r.json().get("items", [])]
        out = []
        for u in [u for u in urls if u][:limit]:
            img = requests.get(u, timeout=15)
            if img.ok and img.content:
                out.append(img.content)
        return out
    except Exception as exc:
        logger.info(f"Trend thumbnails skipped: {exc}")
        return []


def _youtube_trends(limit: int = 12) -> list[str]:
    """Most-viewed meditation/sleep videos of the last 30 days (needs YOUTUBE_API_KEY)."""
    key = os.environ.get("YOUTUBE_API_KEY", "")
    if not key:
        return []
    import requests
    after = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        r = requests.get("https://www.googleapis.com/youtube/v3/search", timeout=20, params={
            "part": "snippet", "q": "meditation music|sleep music|relaxing music", "type": "video",
            "order": "viewCount", "publishedAfter": after, "maxResults": limit, "videoDuration": "long",
            "key": key})
        r.raise_for_status()
        return [it["snippet"]["title"] for it in r.json().get("items", [])]
    except Exception as exc:
        logger.info(f"YouTube trend lookup skipped: {exc}")
        return []


# ── stage 1: research ───────────────────────────────────────────────────────────

CONCEPT_SCHEMA = {
    "type": "object",
    "properties": {
        "theme": {"type": "string", "enum": sorted(THEMES)},
        "angle": {"type": "string", "description": "the specific idea of this video, e.g. 'rainy night cabin for falling asleep'"},
        "audience": {"type": "string"},
        "working_title": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "trend_notes": {"type": "string", "description": "what you found about current demand and why this video now"},
    },
    "required": ["theme", "angle", "audience", "working_title", "keywords", "trend_notes"],
    "additionalProperties": False,
}


# Promises a video can only keep when the matching setting is on: (setting, sentence pattern).
_SETTING_CLAIMS = (
    ("music_fade_out_minutes", re.compile(r"\b(music|pad|melody|piano|drone)\b[^.]{0,60}\bfades?\b|\bfades? (out|away)\b", re.I)),
    ("sleep_dim_minutes", re.compile(r"\b(screen|picture|image|video)\b[^.]{0,40}\b(dims?|dimming|darkens?)\b|"
                                     r"\b(dims?|darkens?)\b[^.]{0,20}\b(screen|picture)\b|near-dark", re.I)),
    ("black_screen_after", re.compile(r"\bblack screen\b|\b(screen|picture)\b[^.]{0,30}\b(goes|turns|fades to) "
                                      r"(black|dark)\b|\bdark screen\b", re.I)),
)


def strip_unsupported(text: str, s) -> str:
    """Drop sentences that promise a fade-out, dimming or black screen the settings do not produce."""
    off = [rx for name, rx in _SETTING_CLAIMS
           if not (int(getattr(s, name, 0) or 0) > 0
                   or (name == "sleep_dim_minutes" and int(getattr(s, "black_screen_after", 0) or 0) > 0))]
    if not off or not text:
        return text
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    kept = [p for p in parts if not any(rx.search(p) for rx in off)]
    if len(parts) == 1 and not kept:                # one clause: cut it at the claim instead of losing it all
        first = min(m.start() for rx in off for m in [rx.search(text)] if m)
        head = text[:first]
        joins = list(re.finditer(r",|;|\s[-–]\s|\b(with|and|while|as|so|then)\b", head, re.I))
        if joins:
            head = head[:joins[-1].start()]
        return head.strip(" ,;:-–") or text
    return " ".join(kept).strip()


def research(s, recent: list[dict], slug: str, theme: str | None = None,
             minutes: float = 60, brief: dict | None = None) -> tuple[dict, str]:
    """Returns (concept, by) where by is 'claude' or 'local'. *brief*: the user's custom theme."""
    if theme and theme not in THEMES:
        raise ValueError(f"unknown theme {theme!r}")
    catalog = "\n".join(f"- {k}: {v['label']} ({v['purpose']})" for k, v in THEMES.items())
    history = "\n".join(f"- [{r.get('theme')}] {r.get('title')}" for r in recent[-15:]) or "- (no videos yet)"
    trends = _youtube_trends()
    trend_txt = "\n".join(f"- {t}" for t in trends) if trends else "(not available)"
    _, grounding = _audio_grounding(s, THEMES[theme] if theme else {})
    prompt = (
        f"Plan the next video for this channel. Length: {minutes:.0f} minutes.\n\n"
        f"{_identity()}"
        f"Themes you can choose from:\n{catalog}\n\n"
        f"{'The theme is fixed: ' + theme + '. Choose the angle within it.' if theme else 'Choose the theme.'}\n\n"
        f"{_brief_note(brief)}"
        f"Recent videos on the channel (do not repeat an angle; vary themes):\n{history}\n\n"
        f"Most-viewed long meditation videos on YouTube in the last 30 days:\n{trend_txt}\n\n"
        f"{NICHE_INSIGHTS}\n\n"
        + ("Use web search (a few queries) to check what calm/sleep/meditation content people are looking "
           "for right now, seasonal moments, and title wording that works. " if s.web_research else "")
        + f"{variety_brief(getattr(s, 'out_root', None))}\n\n"
        + "Pick one concrete angle with strong search demand that fits the channel: a specific place, season, "
          "weather or moment (e.g. 'snowfall over a Norwegian fjord village at night', 'monsoon rain on a Kerala "
          "houseboat'), never a generic 'relaxing nature'. working_title is a draft title idea; keywords are 6-12 "
          "search phrases people really type (long-tail included).\n\n"
        + grounding
        + "\nThe angle and working_title describe only what this production can really do: never promise that "
          "the music fades out, the screen dims or turns black, or any sound or instrument not listed above."
    )
    data = _ask(s, CONCEPT_SCHEMA, prompt, slug, "research", web_search=bool(s.web_research), effort="high")
    if data and data.get("theme") in THEMES and (not theme or data["theme"] == theme):
        data["keywords"] = [k for k in data.get("keywords", []) if isinstance(k, str)][:15]
        for key in ("angle", "working_title"):
            if isinstance(data.get(key), str):
                data[key] = strip_unsupported(data[key], s)
        return data, "claude"
    concept = local_concept(theme, recent, slug)
    if brief and brief.get("text"):
        concept.update(angle=brief["text"], working_title=brief["text"].title(),
                       keywords=[brief["text"].lower(), *concept["keywords"]][:12])
    return concept, "local"


def _brief_note(brief: dict | None) -> str:
    if not brief or not brief.get("text"):
        return ""
    from meditation.custom import research_note
    return research_note(brief) + "\n\n"


def local_concept(theme: str | None, recent: list[dict], slug: str) -> dict:
    key, th = pick_theme(theme, recent=[r.get("theme") for r in recent if r.get("theme")],
                         rng=random.Random(slug))
    return {"theme": key, "angle": th["label"], "audience": th["purpose"],
            "working_title": random.Random(slug).choice(th["title_hooks"]),
            "keywords": th["image_queries"], "trend_notes": "local planner (Claude not used)"}


# ── variety memory ──────────────────────────────────────────────────────────────

def recent_creative(out_root, limit: int = 30) -> dict[str, list[str]]:
    """What the channel's last *limit* videos already used: titles, places, thumbnail words,
    chapter names, shots and angles (read from their plan.json / seo.json)."""
    from pathlib import Path
    out: dict[str, list[str]] = {"titles": [], "places": [], "thumbnail_text": [], "chapters": [],
                                 "shots": [], "angles": []}
    try:
        root = Path(out_root) if out_root else None
        if not root or not root.exists():
            return out
        dirs = sorted((d for d in root.iterdir() if d.is_dir() and d.name.startswith("med_")),
                      key=lambda d: d.stat().st_mtime)[-limit:]
    except OSError:
        return out
    from jsonio import read_json
    for d in dirs:
        saved = read_json(d / "plan.json", default={}) or {}
        plan = saved.get("plan") or {}
        concept = saved.get("concept") or {}
        seo = read_json(d / "seo.json", default={}) or {}
        if seo.get("title"):
            out["titles"].append(str(seo["title"]))
        if plan.get("place"):
            out["places"].append(str(plan["place"]))
        if plan.get("thumbnail_text"):
            out["thumbnail_text"].append(str(plan["thumbnail_text"]))
        out["chapters"] += [str(c.get("title")) for c in plan.get("chapters") or [] if isinstance(c, dict)]
        out["shots"] += [str(sc.get("shot") or sc.get("footage_query") or "") for sc in plan.get("scenes") or []
                         if isinstance(sc, dict) and (sc.get("shot") or sc.get("footage_query"))]
        if concept.get("angle"):
            out["angles"].append(str(concept["angle"]))
    for k, v in out.items():
        out[k] = list(dict.fromkeys(x for x in v if x))
    return out


def variety_brief(out_root, limit: int = 30) -> str:
    """Prompt text: everything recent videos used, which this video must not repeat."""
    used = recent_creative(out_root, limit)
    if not any(used.values()):
        return "This is one of the channel's first videos: set a high bar for the look and the wording."
    parts = ["ALREADY USED by the channel's recent videos - this video must feel clearly new, so do NOT repeat "
             "or lightly reword any of these:"]
    names = {"angles": "Angles", "places": "Places", "titles": "Titles", "thumbnail_text": "Thumbnail words",
             "chapters": "Chapter names", "shots": "Shots / footage subjects"}
    for k, label in names.items():
        if used[k]:
            parts.append(f"- {label}: " + "; ".join(used[k][-40:]))
    return "\n".join(parts)


# ── stage 2: script ─────────────────────────────────────────────────────────────

def _script_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "place": {"type": "string", "description": "the one place / setting the whole video lives in"},
            "title_idea": {"type": "string"},
            "scenes": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "scene": {"type": "string", "enum": sorted(SCENE_INFO)},
                    "variant": {"type": "string"},
                    "minutes_on_screen": {"type": "number"},
                    "shot": {"type": "string", "description": "what the real footage shows: subject, place, "
                                                              "light, camera movement"},
                    "footage_query": {"type": "string"},
                },
                "required": ["scene", "variant", "minutes_on_screen", "shot", "footage_query"],
                "additionalProperties": False,
            }},
            "music": {
                "type": "object",
                "properties": {
                    "base_hz": {"type": "number"}, "chord": {"type": "array", "items": {"type": "integer"}},
                    "beat_hz": {"type": "number"}, "rain": {"type": "number"}, "ocean": {"type": "number"},
                    "wind": {"type": "number"}, "stream": {"type": "number"}, "bowls_per_minute": {"type": "number"},
                    "brief": {
                        "type": "object",
                        "description": "the music this video gets, composed fresh for it",
                        "properties": {
                            "style": {"type": "string", "description": "2-5 word music style name"},
                            "instruments": {"type": "array", "items": {"type": "string"}},
                            "tempo_bpm": {"type": "integer"},
                            "mood": {"type": "string"},
                            "trend_note": {"type": "string", "description": "why this style works in the niche now"},
                        },
                        "required": ["style", "instruments", "tempo_bpm", "mood", "trend_note"],
                        "additionalProperties": False,
                    },
                },
                "required": ["base_hz", "chord", "beat_hz", "rain", "ocean", "wind", "stream", "bowls_per_minute",
                             "brief"],
                "additionalProperties": False,
            },
            "thumbnail_text": {"type": "string"},
            "thumbnail_sub": {"type": "string"},
            "chapters": {"type": "array", "items": {
                "type": "object",
                "properties": {"minute": {"type": "integer"}, "title": {"type": "string"}},
                "required": ["minute", "title"], "additionalProperties": False,
            }},
            "creative_notes": {"type": "string"},
        },
        "required": ["place", "title_idea", "scenes", "music", "thumbnail_text", "thumbnail_sub", "chapters",
                     "creative_notes"],
        "additionalProperties": False,
    }


REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "description": "0-100 against the checklist"},
        "problems": {"type": "array", "items": {"type": "string"}},
        "fix_brief": {"type": "string", "description": "exact instructions for the rewrite"},
    },
    "required": ["score", "problems", "fix_brief"],
    "additionalProperties": False,
}

SCRIPT_CHECKLIST = (
    "Quality checklist (100 points):\n"
    "- 20 one cohesive, specific place/setting that matches the concept and mood (no random mix of locations)\n"
    "- 20 every shot is a DIFFERENT real subject, concretely described (subject, place, light, camera move), "
    "and its footage_query is a precise 2-5 word stock search for exactly that shot\n"
    "- 15 the order makes a calm visual journey (e.g. wide establishing shot -> details -> stillness), "
    "no jarring jumps in light or colour\n"
    "- 15 nothing repeats or lightly rewords what the channel already used (see the ALREADY USED list)\n"
    "- 10 chapter names are specific to this video's places/moments, not generic ('Settle in', 'Deep rest')\n"
    "- 10 thumbnail_text: 1-3 strong words a viewer would click, truthful; thumbnail_sub a clear benefit\n"
    "- 10 the music recipe suits the purpose (delta for sleep, alpha/theta for calm, beta for focus) and "
    "only names sounds that really exist\n"
)

MIN_SCRIPT_SCORE = 85


def shot_count(fmt: str, s) -> int:
    """How many different shots the script plans: one per real clip (Settings: footage clips per video,
    4-40). ambient_room is one calm hero setting (2 angles at most), Quran videos use 3-5 quiet skies."""
    if fmt == "ambient_room":
        return 2
    if fmt == "quran_recitation":
        return 5
    try:
        n = int(getattr(s, "scenic_clips_count", 20) or 20)
    except (TypeError, ValueError):
        n = 20
    return max(4, min(40, n))


def write_script(concept: dict, minutes: float, s, slug: str) -> tuple[dict, str]:
    th = THEMES[concept["theme"]]
    fmt = resolve_format_style(concept["theme"], s)
    assets, grounding = _audio_grounding(s, th)
    scenes_txt = "\n".join(f"- {k}: {d}. variants: {', '.join(VARIANTS[k])}" for k, d in SCENE_INFO.items())
    try:
        from meditation.footage import load_used
        recent_q = [q for q in load_used()["queries"] if q][-24:]
    except Exception:
        recent_q = []
    footage_txt = (
        f"\nReal-footage ideas for THIS theme (its own visual world): {', '.join(th.get('footage') or [])}.\n"
        f"Footage searches already used by recent videos - do NOT reuse or closely repeat them: "
        f"{', '.join(recent_q) if recent_q else '(none yet)'}.\n"
        f"Expected lighting/mood for EVERY clip: {th.get('mood', 'day')} (do NOT mix bright daytime clips into night/cozy themes).\n"
        "Every scene of this video must show a DIFFERENT real subject (e.g. not two rain-on-glass shots).\n"
        f"Animated scenes that suit this theme (use these for the 'scene' field): "
        f"{', '.join(THEME_SCENES.get(concept['theme'], list(SCENE_INFO)))}.\n")
    n_shots = shot_count(fmt, s)
    if fmt == "ambient_room":
        scene_rule = (
            "- ARCHETYPE: ambient_room (Ambient Renders / Nomadic Ambience style). "
            "Choose 1 hero scene (or 2 closely matched angles of the SAME cozy setting) that stays calm "
            "and immersive without jarring scene cuts; minutes_on_screen 3-4."
        )
    elif fmt == "scenic_film":
        scene_rule = (
            f"- ARCHETYPE: scenic_film (Scenic Relaxation / 4K Relaxation Film style). "
            f"Choose {n_shots} distinct 4K nature/aerial shots belonging to ONE cohesive region or biome "
            "(e.g. Swiss Alps, Norway Fjords, Dolomites, Iceland Waterfalls, Pacific Coast); minutes_on_screen 1.5-2.5."
        )
    elif fmt == "quran_recitation":
        scene_rule = (
            "- ARCHETYPE: quran_recitation (Omar Hisham Al Arabi / Islam Sobhi style). "
            "Choose 3-5 serene, respectful twilight sky, desert, crescent moon, or mosque silhouette scenes; "
            "NO people, NO music terms; minutes_on_screen 2-4."
        )
    else:
        scene_rule = (
            f"- ARCHETYPE: deep_sleep_music (Soothing Relaxation / Meditative Mind / SleepTube style). "
            f"Choose {n_shots} distinct shots of the same place/mood (each a DIFFERENT real subject or angle), "
            "each with one of its scene's variants; minutes_on_screen 1.5-4 per shot before it cross-fades to the next."
        )
    prompt = (
        "Write the production script for this video as a professional film director would: one specific "
        "place, a deliberate shot list and a calm visual journey that holds viewers for the full length.\n\n"
        f"Concept: {json.dumps(concept, ensure_ascii=False)}\n"
        f"Length: {minutes:.0f} minutes. Theme sound defaults: root {th['base_hz']} Hz, chord {th['chord']} "
        f"semitones, binaural beat {th.get('beat_hz')} Hz, textures {th.get('textures')}, bowls/min {th.get('bowls')}.\n\n"
        f"{grounding}\n\n"
        f"{variety_brief(getattr(s, 'out_root', None))}\n"
        f"{_music_avoid(s)}\n\n"
        f"Animated scenes (only a BACKUP used when no real footage is found; pick the closest one for the "
        f"'scene' field - it never names the video):\n{scenes_txt}\n{footage_txt}\n"
        f"Rules:\n{scene_rule}\n"
        "- place: the one specific place / setting of the whole video (e.g. 'Lofoten fishing village in winter', "
        "'Kyoto temple garden in rain'), chosen to fit the concept and NOT used recently.\n"
        "- title_idea: a fresh, specific draft title built from the place and the real sound.\n"
        "- shot: for each scene, one sentence describing the REAL filmed shot - subject, place, light/time of day "
        "and camera movement (e.g. 'slow aerial over snow-covered cabins with warm windows at blue hour'). "
        "Order the shots as a journey: wide establishing views first, then closer calm details, then stillness.\n"
        "- footage_query: a 2-5 word search for REAL filmed stock video (Pexels/Pixabay) matching exactly that "
        "shot and the mood. Landscape, no people, no cars/traffic, no buildings with signs, no text.\n"
        "- music: base_hz 60-300, chord = 2-5 semitone offsets from the root (-12..24), beat_hz 0.5-16 "
        "(delta 1-4 sleep, theta 4-8 meditation, alpha 8-12 relaxation, 12-15 focus), textures 0-0.8 "
        "(0 = off), bowls_per_minute 0-4.\n"
        "- music.brief: the instrumental music composed for THIS video, as the top channels of this niche use "
        "now: style (2-5 words, e.g. 'felt piano lullaby', 'handpan meditation', 'nordic ambient strings'), "
        "2-4 instruments, tempo_bpm 40-100 (sleep 45-60, meditation 50-66, relaxation 60-75, focus 70-90), "
        "mood (3 words) and trend_note. It must suit the place and purpose and differ from the styles of the "
        "channel's last videos listed above. Never vocals.\n"
        "- thumbnail_text: 1-3 big words in the style of top channels (max 20 characters), strictly truthful "
        "(e.g. 'HEAVY RAIN NIGHT', 'NORWAY 4K', 'SNOWY CABIN'); thumbnail_sub: max 40 characters, short truthful "
        "benefit line.\n"
        f"- chapters: 3-6 chapters across the {minutes:.0f} minutes, first at minute 0, each named after the "
        "place or moment on screen then (e.g. 'Blue hour over the fjord'), never generic.\n"
        "- creative_notes: one or two sentences on the idea.\n\n"
        f"{SCRIPT_CHECKLIST}"
    )
    data = _ask(s, _script_schema(), prompt, slug, "script", effort="high")
    plan = clean_script(data, concept, minutes, s) if data else None
    if plan:
        plan = review_script(plan, data, prompt, concept, minutes, s, slug)
        plan["format_style"] = fmt
        plan["verified_assets"] = assets
        return plan, "claude"
    plan = local_script(concept, minutes, s, slug)
    plan["format_style"] = fmt
    plan["verified_assets"] = assets
    return plan, "local"


def review_script(plan: dict, raw: dict, prompt: str, concept: dict, minutes: float, s, slug: str) -> dict:
    """
    A second Claude pass grades the script against SCRIPT_CHECKLIST. Below MIN_SCRIPT_SCORE the script is
    rewritten once with the reviewer's notes, and the rewrite is graded too; the better-graded one is kept.
    The grade is saved on the plan ("review").
    """
    def grade(p_raw: dict) -> dict | None:
        r = _ask(s, REVIEW_SCHEMA, (
            "Grade this meditation video production script strictly against the checklist. Be a demanding "
            f"editor.\n\nBrief the writer had:\n{prompt}\n\nScript:\n{json.dumps(p_raw, ensure_ascii=False)}"),
            slug, "script_review", effort="medium")
        if not r:
            return None
        r["score"] = max(0, min(100, int(r.get("score") or 0)))
        r["problems"] = [str(x)[:200] for x in r.get("problems") or []][:8]
        return r

    first = grade(raw)
    if not first:
        return plan
    plan["review"] = {"score": first["score"], "problems": first["problems"], "rewrites": 0}
    if first["score"] >= MIN_SCRIPT_SCORE:
        return plan
    data = _ask(s, _script_schema(), (
        f"{prompt}\n\nAn editor graded your first draft {first['score']}/100.\nProblems: "
        f"{'; '.join(first['problems'])}\nFix it: {first.get('fix_brief', '')}\n\nFirst draft:\n"
        f"{json.dumps(raw, ensure_ascii=False)}\n\nWrite the improved script."), slug, "script", effort="high")
    better = clean_script(data, concept, minutes, s) if data else None
    if not better:
        return plan
    second = grade(data)
    score = second["score"] if second else first["score"]
    if score < first["score"]:
        return plan
    better["review"] = {"score": score, "problems": (second or first)["problems"], "rewrites": 1,
                        "first_score": first["score"]}
    return better


def _clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return default


def clean_script(data: dict, concept: dict, minutes: float, s) -> dict | None:
    """Validate and clamp Claude's script. Returns None if nothing usable is left."""
    th = THEMES[concept["theme"]]
    fmt = resolve_format_style(concept["theme"], s)
    max_scenes = max(5, shot_count(fmt, s))
    min_scenes = 1 if fmt == "ambient_room" else 2
    scenes = []
    suited = THEME_SCENES.get(concept["theme"]) or list(SCENE_INFO)
    for k, it in enumerate((data.get("scenes") or [])[:max_scenes]):
        name = it.get("scene")
        if name not in SCENE_INFO:
            continue
        if name not in suited:                   # keep the animated fallback on-theme too
            name = suited[k % len(suited)]
        variant = it.get("variant") if it.get("variant") in VARIANTS[name] else next(iter(VARIANTS[name]))
        scenes.append({"scene": name, "variant": variant,
                       "seconds": round(_clamp(it.get("minutes_on_screen"), 1.5, 4, 2.5) * 60),
                       "shot": " ".join(str(it.get("shot") or "").split())[:160],
                       "footage_query": " ".join(str(it.get("footage_query") or "").split()[:6])[:60]})
    if len(scenes) < min_scenes:
        return None
    m = data.get("music") or {}
    chord = [int(c) for c in (m.get("chord") or []) if isinstance(c, (int, float)) and -12 <= c <= 24][:5]
    if len(chord) < 2:
        chord = list(th["chord"])
    if 0 not in chord:
        chord = [0] + chord[:4]
    textures = {k: round(_clamp(m.get(k), 0, 0.8, 0), 2) for k in ("rain", "ocean", "wind", "stream")}
    music = {"base_hz": round(_clamp(m.get("base_hz"), 60, 300, th["base_hz"]), 2), "chord": chord,
             "beat_hz": round(_clamp(m.get("beat_hz"), 0.5, 16, th.get("beat_hz") or 6), 2),
             "textures": {k: v for k, v in textures.items() if v > 0},
             "bowls": round(_clamp(m.get("bowls_per_minute"), 0, 4, th.get("bowls") or 0), 2),
             "brief": _music_brief(m.get("brief"), th, s, concept)}
    return {"scenes": scenes, "music": music,
            "place": " ".join(str(data.get("place") or "").split())[:80],
            "title_idea": " ".join(str(data.get("title_idea") or "").split())[:100],
            "thumbnail_text": (str(data.get("thumbnail_text") or th["label"]).strip()[:20] or th["label"]),
            "thumbnail_sub": str(data.get("thumbnail_sub") or "").strip()[:40],
            "chapters": clean_chapters(data.get("chapters") or [], minutes),
            "creative_notes": str(data.get("creative_notes") or "")[:500]}


def clean_chapters(chapters: list, minutes: float) -> list[dict]:
    """YouTube needs >=3 chapters, the first at 0:00, each at least 10 s long."""
    seen, out = set(), []
    for c in sorted(chapters, key=lambda c: c.get("minute", 0) if isinstance(c, dict) else 0):
        if not isinstance(c, dict):
            continue
        try:
            mnt = int(c.get("minute", 0))
        except (TypeError, ValueError):
            continue
        title = str(c.get("title") or "").strip()[:60]
        if not title or mnt in seen or not 0 <= mnt < minutes:
            continue
        seen.add(mnt)
        out.append({"minute": mnt, "title": title})
    if out and out[0]["minute"] != 0:
        out.insert(0, {"minute": 0, "title": "Settle in"})
    return out if len(out) >= 3 else []


# Chapter names for the local planner (Claude unavailable): drawn at random per video so they vary.
_LOCAL_CHAPTERS = {
    "sleep": ["Lights down", "Slow breathing", "Drifting off", "Into deep sleep", "Quiet night", "Still waters",
              "The long rest", "Soft darkness", "Night deepens", "Until morning"],
    "focus": ["Clear mind", "First deep work", "In the flow", "Steady pace", "Second wind", "Calm focus",
              "Long stretch", "Final push"],
    "meditation": ["Arrive", "Breath awareness", "Open stillness", "Inner quiet", "Spacious mind", "Return",
                   "Grounding", "Resting awareness"],
    "relaxation": ["Unwind", "Shoulders drop", "Slow down", "Easy breathing", "Warm calm", "Gentle drift",
                   "Soft stillness", "Peaceful hour"],
}


def local_script(concept: dict, minutes: float, s, slug: str) -> dict:
    rng = random.Random(slug)
    key = concept["theme"]
    th = THEMES[key]
    fmt = resolve_format_style(key, s)
    pool = list(THEME_SCENES.get(key, list(SCENE_INFO)))
    rng.shuffle(pool)
    footage_pool = list(th.get("footage") or [])
    rng.shuffle(footage_pool)
    if fmt == "ambient_room":
        n = 1
    elif fmt == "scenic_film":
        n = max(4, min(shot_count(fmt, s), max(len(footage_pool), 6)))
    else:
        n = max(2, min(shot_count(fmt, s), max(len(footage_pool), len(pool))))
    scenes = []
    for i in range(n):
        sc = pool[i % len(pool)]
        fq = footage_pool[i % len(footage_pool)] if footage_pool else ""
        scenes.append({"scene": sc, "variant": rng.choice(list(VARIANTS[sc])),
                       "seconds": rng.choice([120, 150, 180]), "footage_query": fq})
    q = max(1, int(minutes // 4))
    names = rng.sample(_LOCAL_CHAPTERS.get(th.get("purpose", ""), _LOCAL_CHAPTERS["relaxation"]), 4)
    return {"scenes": scenes, "place": "", "title_idea": "",
            "music": {"base_hz": th["base_hz"], "chord": list(th["chord"]), "beat_hz": th.get("beat_hz") or 6,
                      "textures": dict(th.get("textures") or {}), "bowls": th.get("bowls") or 0,
                      "brief": _music_brief(None, th, s, slug)},
            "thumbnail_text": th["label"][:20], "thumbnail_sub": "",
            "chapters": clean_chapters([{"minute": i * q, "title": n} for i, n in enumerate(names)], minutes),
            "creative_notes": "local planner (Claude not used)"}


def sound_recipe(concept: dict, plan: dict) -> dict:
    """Theme dict for meditation.music with the script's music recipe applied."""
    th = dict(THEMES[concept["theme"]])
    m = plan["music"]
    th.update(base_hz=m["base_hz"], chord=m["chord"], beat_hz=m["beat_hz"],
              textures=m["textures"], bowls=m["bowls"])
    th["key"] = concept["theme"]
    if m.get("brief"):
        th["music_brief"] = m["brief"]
    return th


def _music_avoid(s) -> str:
    from meditation import music_ai
    return music_ai.avoid_text(getattr(s, "out_root", None), int(getattr(s, "music_avoid_recent", 10) or 10))


def _music_brief(raw, th: dict, s, seed) -> dict:
    """The video's music brief: Claude's, unless it is missing or repeats a recent video's style."""
    from meditation import music_ai
    recent = music_ai.recent_styles(getattr(s, "out_root", None), int(getattr(s, "music_avoid_recent", 10) or 10))
    if not isinstance(seed, str):
        seed = str((seed or {}).get("angle") or (seed or {}).get("theme") or "")
    return music_ai.clean_brief(raw, th, recent, seed)


# ── stage: SEO ──────────────────────────────────────────────────────────────────

SEO_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "description", "tags"],
    "additionalProperties": False,
}

_ARCHETYPE_TITLE_GUIDE = {
    "ambient_room": "Rain/Ambience competitor style: '<Setting & Sound> for Deep Sleep | <Length> Cozy Night Ambience' (include '(Dark Screen)' only if black_screen_after or sleep_dim_minutes is active).",
    "scenic_film": "Scenic 4K competitor style: '<Place/Biome> 4K - Scenic Relaxation Film with Calming Soundscape | <Length>'",
    "deep_sleep_music": "Deep Sleep competitor style: 'DEEP SLEEP MUSIC | <Length> <Benefit/Frequency> for Restful Night'",
    "quran_recitation": "Quran Recitation style: '<Surah Name> - Peaceful Quran Recitation by <Reciter> | <Length> (Arabic & English)'",
}


def on_screen(plan: dict | None) -> list[str]:
    """Truthful list of what the finished video shows."""
    plan = plan or {}
    seen = [str(x) for x in plan.get("footage_seen") or [] if x]
    if seen:
        return seen[:24]
    shots = [str(sc.get("shot") or sc.get("footage_query") or "") for sc in plan.get("scenes") or []]
    if any(shots) and plan.get("visual") != "animated":
        return [x for x in shots if x][:24]
    return [str(sc.get("scene", "")).replace("_", " ") for sc in plan.get("scenes") or []]


def write_seo(base: dict, theme: dict, minutes: float, slug: str, s=None, concept: dict | None = None,
              plan: dict | None = None, length_text: str = "") -> dict | None:
    if s is None:
        from meditation import settings as med_settings
        s = med_settings.load()
    assets, grounding = _audio_grounding(s, theme)
    fmt = (plan or {}).get("format_style") or resolve_format_style((concept or {}).get("theme") or "", s)
    facts = {
        "theme": theme["label"], "purpose": theme["purpose"], "length": length_text,
        "format_style": fmt,
        "angle": (concept or {}).get("angle"), "keywords": (concept or {}).get("keywords"),
        "place": (plan or {}).get("place") or "",
        # What is really on screen: the chosen clips' own descriptions, else the script's shot list. The
        # animated backup scene names ("moonlit lake") are used only when the video really is animated.
        "on_screen": on_screen(plan),
        "sound": {"binaural_beat_hz": theme.get("beat_hz"), "textures": list((theme.get("textures") or {})),
                  "singing_bowls": bool(theme.get("bowls")),
                  "real_music_categories": assets.get("music_categories") or [],
                  "real_sfx_stems": assets.get("sfx_stems") or []},
        "draft_title": base["title"],
    }
    prompt = (
        f"{_identity()}"
        f"Write the YouTube metadata for this finished video. Facts: {json.dumps(facts, ensure_ascii=False)}\n\n"
        f"{grounding}\n\n"
        f"Title pattern for this format: {_ARCHETYPE_TITLE_GUIDE.get(fmt, '')}\n"
        "The title, description and tags may only name places, subjects and weather that appear in 'on_screen' "
        "or 'place' (never a lake, aurora, rain or forest that is not really shown).\n"
        f"Rules: title under 90 characters and it must contain '{length_text}'; lead with the main search "
        "phrase; no emojis in the title; NEVER mention instruments or effects not in VERIFIED PRODUCTION CAPABILITIES. "
        "The pattern is a guide, not a template: word this title freshly and specifically (place, weather, "
        "sound), different from every recent title below.\n"
        "description: 3 short paragraphs (180-260 words in all) for the top of the description: (1) the main "
        "search phrase in the first sentence and what the viewer sees and hears, (2) what it is good for in "
        "non-medical words (sleep, study, unwinding) and how to use it, (3) a warm line inviting them to "
        "subscribe/save it. Use the keywords naturally, no keyword lists. "
        "tags: 20-30 search phrases people really type, from broad ('sleep music') to long-tail "
        "('snowfall sounds for sleeping 3 hours'), the main search phrase first.\n"
        f"Recent titles on the channel (do not echo them): {'; '.join(recent_creative(getattr(s, 'out_root', None))['titles'][-20:]) or '(none)'}"
    )
    data = _ask(s, SEO_SCHEMA, prompt, slug, "seo", effort="medium")
    if not data or not data.get("title"):
        return None
    data["tags"] = [t for t in data.get("tags", []) if isinstance(t, str)][:40]
    return data


def repair_seo(meta: dict, failed: list[dict], facts: dict, s, slug: str) -> dict | None:
    """Claude rewrites the title / description intro / tags so the failed SEO checks pass, using only
    the video's real facts. None when Claude is not available."""
    prompt = (
        f"{_identity()}"
        "This YouTube video's metadata misses some SEO rules. Rewrite it so every rule passes, keeping it "
        "truthful to the facts (never name a place, sound or instrument that is not in the facts).\n\n"
        f"Facts: {json.dumps(facts, ensure_ascii=False)}\n\n"
        f"Current title: {meta.get('title')}\nCurrent description intro: {meta.get('intro') or ''}\n"
        f"Current tags: {', '.join(meta.get('tags') or [])}\n\n"
        "Failed rules:\n" + "\n".join(f"- {c['label']}: {c['tip']}" for c in failed) + "\n"
        + ("IMPORTANT: the video does NOT contain the things listed after 'remove:' above. Do not use those words "
           "anywhere - not in the title, not in the description, not in any tag, not even as a search phrase.\n"
           if any(c.get("id") == "truthful" for c in failed) else "")
        + "\n"
        "Return title (45-90 characters, main search phrase first, the length at the end), description "
        "(the intro only: 3 short paragraphs, 220-320 words, the main search phrase in the first sentence; "
        "chapters, credits and hashtags are added automatically) and 20-30 tags."
    )
    data = _ask(s, SEO_SCHEMA, prompt, slug, "seo_repair", effort="medium")
    if not data or not data.get("title"):
        return None
    data["tags"] = [t for t in data.get("tags", []) if isinstance(t, str)][:40]
    return data
