"""
Generates YouTube SEO metadata via Claude.

Claude is instructed to return strict JSON; this module validates the
structure and enforces YouTube character limits before persisting to seo.json.
"""
import datetime
import json
import logging

from jsonio import atomic_write_text as _atomic_write_text
import re
from pathlib import Path
from typing import NotRequired, TypedDict

import anthropic

from config import ANTHROPIC_API_KEY, CHANNEL_NICHE, CLAUDE_MODEL

logger = logging.getLogger(__name__)

MAX_TITLE_CHARS = 100
MAX_TAGS = 15

# Computed at call time, not import time, so a long-running dashboard/
# scheduler process rolls over to the new year correctly instead of staying
# pinned to whatever year it happened to start in.
def _current_year() -> str:
    return str(datetime.datetime.now().year)
MAX_HASHTAGS = 3


class SeoData(TypedDict):
    title: str
    description: str
    tags: list[str]
    hashtags: list[str]
    title_alternatives: NotRequired[list[str]]   # v3: runner-up titles from the Title AI


def generate_seo(keyword: str, script_path: Path, output_path: Path) -> SeoData:
    """
    Generate SEO metadata for *keyword* (uses script excerpt for context).
    Returns a SeoData dict and writes it to *output_path* as JSON.
    Skips generation if *output_path* already exists.
    """
    if output_path.exists():
        logger.info(f"SEO cache hit → {output_path}")
        with open(output_path, encoding="utf-8") as f:
            return json.load(f)

    # Provide the first 2 000 chars of the script as context
    script_excerpt = ""
    if script_path.exists():
        script_excerpt = script_path.read_text(encoding="utf-8")[:2_000]

    logger.info(f"Generating SEO metadata for '{keyword}'…")

    # ── Title AI ───────────────────────────────────────────────────────────────
    # v1/v2 generated exactly one title inline as part of this JSON blob —
    # root cause #5 in the v2 audit ("one-shot generation everywhere;
    # nothing is chosen among alternatives"). titles.py now generates ~100
    # candidates across 10 formula categories, scores every one, and this
    # call just takes the winner. Wrapped so a Title AI failure falls back
    # to asking Claude for a single inline title, exactly like v1/v2 did —
    # SEO generation must never hard-fail because the title engine had a
    # bad day.
    chosen_title: str | None = None
    title_alternatives: list[str] = []
    try:
        import titles as _titles
        slug = output_path.parent.name
        competitor_titles: list[str] = []
        try:
            import competitor as _comp
            for sig in _comp.get_actionable_signals(limit=5):
                if sig.get("title"):
                    competitor_titles.append(sig["title"])
        except Exception:
            pass
        title_result = _titles.run_title_engine(
            keyword, slug=slug, script_summary=script_excerpt[:600],
            competitor_titles=competitor_titles or None,
        )
        top = title_result.get("top", [])
        if top:
            chosen_title = top[0]["content"]
            title_alternatives = [t["content"] for t in top[1:]]
    except Exception as exc:
        logger.warning(f"Title AI unavailable, falling back to inline title generation: {exc}")

    _year = _current_year()
    title_instruction = (
        f'The title has already been decided by the Title AI: "{chosen_title}"\n'
        f'Do NOT invent a new title — use this exact string for the "title" field.'
        if chosen_title else
        f"""Write the title using ONE of these proven high-CTR formulas — the
year shown is an EXAMPLE FORMAT ONLY, always substitute the real current
year ({_year}), never copy a year literally from these examples:
  • Numbers: "7 AI Tools That [Benefit] in {_year} (I Tested All of Them)"
  • Contrast: "Why [Common Belief] Is WRONG — [Real Truth]"
  • How-to + benefit: "How to [Outcome] in [Short Time] (Even If You're a Beginner)"
  • Secret reveal: "The AI Tool Nobody Talks About (But You Need to Know)"
  • I tested: "I Tried [X] — Here's the Honest Truth"
  • Curiosity gap: "What Happens When You [Do Unusual Thing With AI]"
Under 70 characters (ideal), never over 100. Must contain the primary keyword naturally.
If you reference a year at all, it must be {_year} — never an earlier year."""
    )

    prompt = f"""You are a YouTube SEO and growth specialist for a {CHANNEL_NICHE} channel.
Your titles consistently achieve 8-12% CTR. You know YouTube's algorithm deeply.

Video topic: "{keyword}"

Script excerpt (first 2 000 chars):
{script_excerpt}

Return ONLY a JSON object — no markdown, no explanation, no code fences.

{{
  "title": "...",
  "description": "...",
  "tags": ["tag1", ..., "tag15"],
  "hashtags": ["#Tag1", "#Tag2", "#Tag3"]
}}

─── TITLE ───────────────────────────────────────────────────────────────────────
{title_instruction}

─── DESCRIPTION RULES ───────────────────────────────────────────────────────────
Write 500-700 words structured as:
  Line 1-2: Powerful hook (these show before "Show More" — make them compelling)
  Line 3+: What you'll learn (3-5 bullet points with ✅ emoji)
  Then: Timestamps section with [TIMESTAMPS] placeholder
  Then: "🔔 Subscribe for weekly AI tutorials that actually teach you something real."
  Then: "📌 More videos you'll love:" with [RELATED_LINKS] placeholder
  Then: Natural keyword integration (mention keyword 3-4 times)
  End with: [CHANNEL_LINK]

If you reference a year anywhere in the description body, it must be {_year}
— never an earlier year, even as a casual aside.

Write it the way an actual person would, not a template. Never use: "in
today's fast-paced world/digital age", "let's dive in", "in conclusion",
"it's important to note that", "unlock the power of", "game-changer",
"whether you're a beginner or an expert", "buckle up".

─── TAGS RULES ──────────────────────────────────────────────────────────────────
Exactly 15 tags mixing:
  - 3 broad terms (e.g. "artificial intelligence", "AI tools", "tech tutorial")
  - 7 specific mid-tail (e.g. "best ai tools {_year}", "chatgpt tips")
  - 5 long-tail exact-match (e.g. "how to use ai tools for beginners {_year}")
  Each tag under 30 characters. No special chars except spaces and hyphens.
  If any tag references a year, it must be {_year} — never an earlier year.

─── HASHTAGS ─────────────────────────────────────────────────────────────────────
Exactly 3 hashtags. Capitalise each word. Format: #AITools #HowTo #MachineLearning
"""

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    try:
        message = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=1_024,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        raise

    try:
        from cost_tracker import log_usage
        log_usage(
            stage="seo",
            model=CLAUDE_MODEL,
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
            slug=output_path.parent.name,
            keyword=keyword,
        )
    except Exception:
        pass

    raw = message.content[0].text.strip()
    data = _parse_json(raw, keyword)
    if chosen_title:
        data["title"] = chosen_title            # Title AI's pick always wins
        data["title_alternatives"] = title_alternatives
    data = _enforce_limits(data)
    data = _inject_timestamps(data, script_path)  # add this line

    _atomic_write_text(output_path, json.dumps(data, indent=2, ensure_ascii=False))
    logger.info(f"SEO metadata saved → {output_path}")
    return data


MIN_CHAPTER_GAP_S = 10        # YouTube drops ALL chapters if any is shorter
MIN_CHAPTERS = 3              # ...or if there are fewer than 3
_STOPWORDS = set("the a an and or of to in on for with is are this that you your it its how what why "
                 "be can will from by at as".split())


def _fmt_ts(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _audio_duration(script_path: Path, word_count: int) -> float:
    """Real voice-over length (ffprobe on voice.mp3), else a TTS-rate-aware estimate."""
    voice = script_path.parent / "voice.mp3"
    if voice.exists():
        try:
            from assemble import _probe_duration
            return float(_probe_duration(voice))
        except Exception:
            pass
    try:
        from config import TTS_RATE, WORDS_PER_MINUTE
        rate = 1 + int(str(TTS_RATE).strip().rstrip("%") or 0) / 100
    except Exception:
        WORDS_PER_MINUTE, rate = 150, 1.0
    return word_count / (WORDS_PER_MINUTE * rate) * 60


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9']+", text.lower()) if w not in _STOPWORDS and len(w) > 2}


def build_chapters(script_text: str, outline: dict | None, duration_s: float) -> list[tuple[float, str]]:
    """
    Chapters as (start_seconds, title). Section titles come from the script
    outline; each is placed at the paragraph that best matches its
    title/key point (in order), and times are scaled to the real audio
    length. Chapters closer than MIN_CHAPTER_GAP_S are merged.
    """
    clean = re.sub(r"\[VISUAL:[^\]]*\]", "", script_text)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", clean) if p.strip()]
    if not paragraphs or duration_s <= 0:
        return []
    word_offsets, total = [], 0
    for p in paragraphs:
        word_offsets.append(total)
        total += len(p.split())
    total = max(total, 1)
    to_time = lambda words: words / total * duration_s  # noqa: E731

    chapters: list[tuple[float, str]] = [(0.0, "Intro")]
    sections = (outline or {}).get("sections") or []
    if sections:
        start_idx = 1
        for sec in sections:
            title = (sec.get("title") or "").strip()
            if not title:
                continue
            want = _tokens(title + " " + (sec.get("key_point") or ""))
            best_i, best_score = None, 0.0
            for i in range(start_idx, len(paragraphs)):
                score = len(want & _tokens(paragraphs[i])) / (len(want) or 1)
                if score > best_score:
                    best_i, best_score = i, score
            if best_i is None:
                continue
            chapters.append((to_time(word_offsets[best_i]), title[:60]))
            start_idx = best_i + 1
    else:
        # No outline: a chapter roughly every 90 s, named after its opening words.
        next_t = 90.0
        for i in range(1, len(paragraphs)):
            t = to_time(word_offsets[i])
            if t >= next_t:
                words = re.findall(r"[\w'’-]+", paragraphs[i])[:6]
                chapters.append((t, " ".join(words).rstrip(".,") or f"Part {len(chapters)}"))
                next_t = t + 90.0
    recap_t = duration_s - 30
    if recap_t > chapters[-1][0] + MIN_CHAPTER_GAP_S:
        chapters.append((recap_t, "Recap & Key Takeaways"))

    # Enforce YouTube's rules: increasing, >= 10 s apart, last one >= 10 s long.
    merged: list[tuple[float, str]] = []
    for t, name in chapters:
        if merged and t - merged[-1][0] < MIN_CHAPTER_GAP_S:
            continue
        merged.append((t, name))
    while len(merged) > 1 and duration_s - merged[-1][0] < MIN_CHAPTER_GAP_S:
        merged.pop()
    return merged if len(merged) >= MIN_CHAPTERS else []


def _inject_timestamps(data: SeoData, script_path: Path) -> SeoData:
    """Replace [TIMESTAMPS] with chapters YouTube will actually accept (or remove it)."""
    if "[TIMESTAMPS]" not in data.get("description", ""):
        return data
    block = ""
    if script_path.exists():
        text = script_path.read_text(encoding="utf-8")
        outline = None
        outline_path = script_path.parent / "outline.json"
        if outline_path.exists():
            try:
                outline = json.loads(outline_path.read_text(encoding="utf-8"))
            except Exception:
                outline = None
        words = len(re.sub(r"\[VISUAL:[^\]]*\]", "", text).split())
        chapters = build_chapters(text, outline, _audio_duration(script_path, words))
        if chapters:
            block = "\n📌 Chapters:\n" + "\n".join(f"{_fmt_ts(t)} {name}" for t, name in chapters)
    data["description"] = data["description"].replace("[TIMESTAMPS]", block)
    return data


def _parse_json(raw: str, keyword: str) -> SeoData:
    """Parse Claude's response, stripping any accidental markdown fences."""
    text = raw
    if text.startswith("```"):
        # Strip opening fence (```json or ```)
        text = text[text.find("\n") + 1 :]
    if text.endswith("```"):
        text = text[: text.rfind("```")].rstrip()

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        logger.error(f"Claude returned invalid JSON for SEO ({exc}). Using fallback.")
        return _fallback(keyword)


def _enforce_limits(data: SeoData) -> SeoData:
    data["tags"] = data.get("tags", [])[:MAX_TAGS]
    data["hashtags"] = data.get("hashtags", [])[:MAX_HASHTAGS]
    title = data.get("title", "")
    if len(title) > MAX_TITLE_CHARS:
        data["title"] = title[: MAX_TITLE_CHARS - 1] + "…"
    return data


def _fallback(keyword: str) -> SeoData:
    words = keyword.split()
    return SeoData(
        title=keyword[:70],
        description=(
            f"In this video we explore {keyword} — everything you need to know "
            f"explained clearly with real examples.\n\nSubscribe for weekly Tech "
            f"and AI tutorials. [CHANNEL_LINK]"
        ),
        tags=(words + ["AI", "tech", "tutorial", "how to", "explained"])[:MAX_TAGS],
        hashtags=["#AI", "#Tech", "#Tutorial"],
    )
