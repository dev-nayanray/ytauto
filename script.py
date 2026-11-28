"""
Generates an original, retention-optimised YouTube script via Claude.

The script uses [VISUAL: …] cues to guide editing; voice.py strips
these before TTS so they never appear in the narration.
"""
import json
import logging

from jsonio import atomic_write_text as _atomic_write_text
import re
from pathlib import Path

import anthropic

from config import ANTHROPIC_API_KEY, CHANNEL_NICHE, CLAUDE_MODEL, TARGET_WORD_COUNT

logger = logging.getLogger(__name__)

_HAIKU_MODEL = "claude-haiku-4-5-20251001"

_SYSTEM = """\
You are an elite YouTube scriptwriter who specialises in viral Tech and AI content.
Your scripts consistently achieve 60%+ audience retention and drive subscriptions.

Your writing style:
  • Open with a SHOCK — a counterintuitive fact, a surprising number, or a bold claim that makes viewers stop scrolling.
  • Use "curiosity loops" — every 90 seconds, hint at something bigger coming later to prevent drop-off.
  • Write like a knowledgeable friend, not a lecturer. Short sentences. Contractions. Energy.
  • Every claim is specific: real tool names, real numbers, real examples.
  • Pattern interrupts every 2–3 minutes to reset viewer attention.
  • Built-in mid-video CTA at the 40% mark (feels natural, not forced).
  • Strong close that makes subscribing feel obvious and valuable.

Include [VISUAL: brief description] inline cues — stripped before TTS, guide the editor.
The first word must NOT be "Hey", "Hi", "Welcome", or "Today".

NEVER use these overused AI-writing tells — a human wrote this, it should
never sound like a template: "in today's fast-paced world/digital age",
"let's dive in/into", "without further ado", "in conclusion", "it's
important to note that", "whether you're a beginner or an expert",
"buckle up", "game-changer", "unlock the power of", "embark on a journey",
"let's face it", "at the end of the day", "in this video, we will explore".
If you catch yourself about to write one of these, say the same thing the
way an actual person would say it out loud to a friend instead.\
"""

_HOOK_SECTION_FORMULA = """\
   Open with ONE of these proven formulas:
   • A shocking statistic: "X% of people don't know that..."
   • A counterintuitive claim: "Everything you've been told about [topic] is wrong."
   • A bold promise: "In the next {minutes} minutes, you'll know exactly how to [outcome]."
   The hook must make the viewer feel they will MISS OUT if they click away."""

_HOOK_SECTION_CHOSEN = """\
   The Hook Optimizer already tested {n_hooks} candidate opening hooks across
   11 hook types and predicted engagement/drop-off/CTR/curiosity for each.
   This one won:

   "{chosen_hook}"

   Open the script with this exact hook (verbatim, or with only the minimal
   wording change needed for it to flow naturally into the next sentence).
   Do NOT replace it with a different hook idea."""

_USER_TEMPLATE = """\
Write a complete YouTube narration script on this topic:
"{keyword}"

Channel niche: {niche}
Target audience: busy people who want real, actionable AI knowledge — not hype.
Target spoken length: {word_count_min}-{word_count} words ({minutes} min at 150 wpm)
— this is a ceiling, not a floor. Do not pad to fill time.
{outline_block}
─── VIRAL STRUCTURE ───────────────────────────────────────────────────────────

1. VIRAL HOOK  (0–30 s)
{hook_section}
   [VISUAL: dramatic opening graphic or eye-catching text]

2. CURIOSITY LOOP INTRO  (30 s–1 min)
   Expand on the hook. Mention 3 specific things they will learn.
   End with: "And I'll also reveal [intriguing thing] at the end that most people miss."
   [VISUAL: animated list / preview of topics]

3. MAIN CONTENT  (split into 3–5 clearly signposted sections)
   Each section must have:
     a) A plain-English explanation with a real, specific example.
     b) A [VISUAL: …] cue every 2–3 sentences.
     c) End each section by teasing the next: "But here's where it gets interesting…"

   At the 40% mark, include a NATURAL mid-video CTA:
   "Quick note — if you find this useful, subscribing takes two seconds and it genuinely helps me keep making these. Now, back to [topic]..."

4. PATTERN INTERRUPT  (every 90–120 s)
   Insert a brief energy reset: a surprising fact, a relatable joke, a "did you know?", or a direct question to the viewer.

5. THE REVEAL  (near the end — this was teased in the intro loop)
   Deliver the "secret" or insight you hinted at in the intro. Make it genuinely valuable.

6. KEY TAKEAWAYS  (30 s)
   3–5 specific, actionable things they can do TODAY. Not vague advice.

7. STRONG CLOSE + CTA  (20 s)
   "If this video saved you time or taught you something new, subscribe — I post every week and the next video on [related topic] is coming [timeframe]."
   Ask a specific comment question to drive engagement.
   [VISUAL: subscribe animation / end screen]

─── HARD RULES ────────────────────────────────────────────────────────────────
• Narration ONLY — no section headers, no stage directions except [VISUAL:] cues.
• Every fact must be accurate. No placeholder stats.
• Do NOT include a title at the top of the script.
• Target length is {word_count} words for a {minutes}-minute video — treat this
  as a hard ceiling, not a floor. Do NOT pad sections, add filler examples, or
  restate points to reach a longer runtime. If the topic runs out of genuinely
  new material before {word_count} words, end the video early rather than
  padding — a tight {minutes}-minute video beats a padded longer one.
• Write the full script now, within {word_count_min}-{word_count} words:\
"""


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)


def _anthropic_known_exhausted() -> bool:
    """See titles.py's version of this function for the full rationale."""
    try:
        from cost_tracker import is_anthropic_known_exhausted
        return is_anthropic_known_exhausted()
    except Exception:
        return False


def _log_cost(stage: str, model: str, usage, slug: str = "", keyword: str = "") -> None:
    try:
        from cost_tracker import log_usage, record_anthropic_success
        log_usage(stage=stage, model=model, input_tokens=usage.input_tokens,
                   output_tokens=usage.output_tokens, slug=slug, keyword=keyword)
        record_anthropic_success()
    except Exception:
        pass


def _extract_json_object(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(m.group())
    except Exception:
        return {}


# ═════════════════════════════════════════════════════════════════════════════
# Script Intelligence — Story Planner
#
# Why this exists
# ----------------
# v1/v2 generated the entire script in a single Claude call: no outline, no
# review pass, no fact-check, no distinction between "does this retain
# viewers" and "does this read naturally out loud." This breaks script
# generation into the discrete stages the growth-platform brief asks for:
#
#   research/evidence → information hierarchy + curiosity loops + scene
#   planning (stage 1, one call) → hook selection (hooks.py, already staged)
#   → draft (stage 2) → retention optimization (stage 3) → voice
#   optimization (stage 4) → fact verification (stage 5, flags only)
#
# Every stage degrades independently: if a later stage's API call fails, the
# pipeline falls back to the previous stage's text rather than failing the
# whole video — a script must always come out the other end.
# ═════════════════════════════════════════════════════════════════════════════

def build_outline(keyword: str, slug: str = "") -> dict:
    """
    Stage 1 — information hierarchy, curiosity-loop planning, and scene
    planning in one pass. Pulls the Viral Score Engine's evidence for this
    keyword (if it was scored via recommend.py) so the outline is grounded
    in *why* this topic was chosen, not just the keyword string alone.
    """
    if not ANTHROPIC_API_KEY or _anthropic_known_exhausted():
        return {}

    evidence_block = ""
    try:
        import db as _db
        for idea in _db.get_ideas(limit=200):
            if idea.keyword.strip().lower() == keyword.strip().lower():
                evidence_block = (
                    f"Viral Score: {idea.viral_score}. Sub-scores: {json.dumps(idea.sub_scores)}"
                )
                break
    except Exception:
        pass

    prompt = f"""You are planning the structure of a YouTube video before any
narration is written, for a video about: "{keyword}"
Channel niche: {CHANNEL_NICHE}
{f"Scoring evidence for why this topic was chosen: {evidence_block}" if evidence_block else ""}

Plan:
  main_takeaway    — the single most important thing a viewer should walk away knowing
  reveal           — the "big reveal" insight to tease early and deliver late (the curiosity-loop payoff)
  sections         — 3-5 sections, each with: title, key_point (the one
                     specific idea this section delivers), curiosity_tease
                     (what it teases about a later section, or "" for the last one)
  key_takeaways    — 3-5 specific, actionable bullet points for the end of the video

Return ONLY JSON, no markdown:
{{"main_takeaway": "...", "reveal": "...",
"sections": [{{"title": "...", "key_point": "...", "curiosity_tease": "..."}}],
"key_takeaways": ["...", "..."]}}"""
    try:
        client = _client()
        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=1200,
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("script_outline", CLAUDE_MODEL, message.usage, slug=slug, keyword=keyword)
        return _extract_json_object(message.content[0].text.strip())
    except Exception as exc:
        logger.warning(f"Outline planning failed for '{keyword}': {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return {}


def _outline_to_block(outline: dict) -> str:
    if not outline:
        return ""
    lines = ["─── PLANNED STRUCTURE (follow this — do not invent a different structure) ───"]
    if outline.get("main_takeaway"):
        lines.append(f"Main takeaway: {outline['main_takeaway']}")
    if outline.get("reveal"):
        lines.append(f"The reveal to tease early and deliver in section 5 (THE REVEAL): {outline['reveal']}")
    for i, sec in enumerate(outline.get("sections", []), 1):
        tease = f" (tease: {sec['curiosity_tease']})" if sec.get("curiosity_tease") else ""
        lines.append(f"  Section {i}: {sec.get('title', '')} — {sec.get('key_point', '')}{tease}")
    if outline.get("key_takeaways"):
        lines.append("Key takeaways to close with: " + "; ".join(outline["key_takeaways"]))
    return "\n".join(lines) + "\n"


def _output_tokens_for(words: int) -> int:
    """Room for a full script: ~1.6 tokens/word plus [VISUAL:] cues, capped at 16k."""
    return max(4096, min(16_000, int(words * 2.2) + 1500))


def _was_truncated(message) -> bool:
    """True when the model stopped because it ran out of output tokens."""
    return getattr(message, "stop_reason", None) == "max_tokens"


def _generate_draft(keyword: str, hook_section: str, outline_block: str, slug: str) -> str:
    """Stage 2 — the original one-shot generation, now informed by the outline."""
    prompt = _USER_TEMPLATE.format(
        keyword=keyword, niche=CHANNEL_NICHE, word_count=TARGET_WORD_COUNT,
        word_count_min=int(TARGET_WORD_COUNT * 0.75),
        minutes=TARGET_WORD_COUNT // 150, hook_section=hook_section,
        outline_block=outline_block,
    )
    try:
        import prompt_registry as _pr
        _pr.track("script_draft", _SYSTEM + "\n---\n" + _USER_TEMPLATE)
    except Exception:
        pass
    client = _client()
    message = client.messages.create(
        model=CLAUDE_MODEL, max_tokens=_output_tokens_for(TARGET_WORD_COUNT),
        system=_SYSTEM, messages=[{"role": "user", "content": prompt}],
    )
    _log_cost("script", CLAUDE_MODEL, message.usage, slug=slug, keyword=keyword)
    if _was_truncated(message):
        # A cut-off draft has no ending / CTA — never voice and publish it.
        raise RuntimeError("Script draft was cut off at the output-token limit")
    return message.content[0].text


def retention_optimization_pass(draft: str, keyword: str, slug: str = "") -> str:
    """
    Stage 3 — review the draft specifically for retention structure: is
    there a pattern interrupt every 90-120s, does the mid-video CTA land
    naturally, does any section ramble without a specific example. Returns
    a revised full script; falls back to the original draft unchanged if
    the call fails.
    """
    if not ANTHROPIC_API_KEY:
        return draft
    prompt = f"""Review this YouTube narration script for a video about "{keyword}"
purely for AUDIENCE RETENTION structure — not general quality.

Check specifically:
  - Is there a genuine pattern interrupt (surprising fact / question / joke)
    roughly every 90-120 seconds of spoken content (~225-300 words)?
  - Does the mid-video CTA (around the 40% mark) feel natural, not forced?
  - Does any section ramble for more than ~150 words without a concrete,
    specific example or number?
  - Does the ending deliver on what the intro's curiosity loop promised?

If you find issues, rewrite ONLY the affected passages to fix them — keep
everything else exactly as-is, including all [VISUAL: ...] cues. If the
script already handles all of this well, return it unchanged.

Do NOT lengthen the script overall — fixing a rambling section means
tightening it, not adding more around it. The revised script's word count
must not exceed the original's.

Return ONLY the full revised script text (narration + [VISUAL:] cues), no
commentary, no markdown fences, nothing else.

SCRIPT:
{draft}"""
    try:
        client = _client()
        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=_output_tokens_for(len(draft.split())),
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("script_retention_pass", CLAUDE_MODEL, message.usage, slug=slug, keyword=keyword)
        if _was_truncated(message):
            logger.warning(f"Retention pass output was cut off for '{keyword}' — keeping the draft.")
            return draft
        revised = message.content[0].text.strip()
        revised_words, draft_words = len(revised.split()), len(draft.split())
        # Guard against the pass expanding the script instead of tightening it
        if revised_words > draft_words * 1.1:
            logger.warning(
                f"Retention pass grew the script ({draft_words}→{revised_words} words) "
                f"for '{keyword}' — keeping the original draft instead."
            )
            return draft
        return revised if revised_words > draft_words * 0.6 else draft
    except Exception as exc:
        logger.warning(f"Retention pass failed for '{keyword}', keeping draft as-is: {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return draft


def voice_optimization_pass(script_text: str, slug: str = "") -> str:
    """
    Stage 4 — polish specifically for spoken delivery via TTS (edge-tts):
    contractions, shorter clauses, no constructs that read fine but sound
    awkward spoken aloud (e.g. long parenthetical asides, ambiguous
    abbreviations). Cheap haiku pass; falls back to the input unchanged.
    """
    if not ANTHROPIC_API_KEY:
        return script_text
    prompt = f"""Lightly edit this YouTube narration script for natural SPOKEN
delivery through text-to-speech — not content changes, just delivery:
  - Use contractions consistently ("it's" not "it is")
  - Break up any sentence longer than ~25 words into shorter ones
  - Spell out abbreviations/acronyms the way they're meant to be spoken the
    first time they appear (keep them as-is after that)
  - Remove any construct that reads fine on a page but sounds stilted aloud
  - Replace any generic AI-writing filler you find (e.g. "in today's
    fast-paced world", "let's dive in", "in conclusion", "it's important
    to note that", "unlock the power of", "game-changer") with how an
    actual person would say the same point out loud

Do NOT change the meaning, facts, structure, or [VISUAL: ...] cues. Return
ONLY the edited script text, no commentary, no markdown fences.

SCRIPT:
{script_text}"""
    try:
        client = _client()
        message = client.messages.create(
            model=_HAIKU_MODEL, max_tokens=_output_tokens_for(len(script_text.split())),
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("script_voice_pass", _HAIKU_MODEL, message.usage, slug=slug)
        if _was_truncated(message):
            logger.warning("Voice pass output was cut off — keeping the prior text.")
            return script_text
        revised = message.content[0].text.strip()
        return revised if len(revised.split()) > len(script_text.split()) * 0.6 else script_text
    except Exception as exc:
        logger.warning(f"Voice optimization pass failed, keeping prior text as-is: {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return script_text


def fact_check_pass(script_text: str, keyword: str, slug: str = "") -> list[dict]:
    """
    Stage 5 — flag claims that look fabricated or suspiciously specific
    with no real basis (e.g. an invented statistic, a tool name that
    doesn't exist). This is a self-critique pass, not real-time web
    verification — it flags for human review via the Quality Gate /
    dashboard rather than silently rewriting "facts" it can't actually
    verify. Returns [] on failure or if nothing is flagged.
    """
    if not ANTHROPIC_API_KEY:
        return []
    prompt = f"""Review this YouTube script about "{keyword}" for factual risk.
Flag any claim that is:
  - A specific statistic or number with no plausible real basis
  - A tool/product/company name that doesn't actually exist
  - A claim that contradicts well-established facts

Do NOT flag normal opinion, generalizations, or things you're simply unsure
about but that are plausible. Only flag genuinely suspicious claims.

Return ONLY JSON: {{"flags": [{{"claim": "...", "reason": "...", "confidence": "low"|"medium"|"high"}}]}}
(empty "flags" array if nothing is suspicious)

SCRIPT:
{script_text[:6000]}"""
    try:
        client = _client()
        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=1000,
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("script_fact_check", CLAUDE_MODEL, message.usage, slug=slug, keyword=keyword)
        parsed = _extract_json_object(message.content[0].text.strip())
        return parsed.get("flags", [])
    except Exception as exc:
        logger.warning(f"Fact-check pass failed for '{keyword}': {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return []


def generate_script(keyword: str, output_path: Path) -> str:
    """
    Generate a script for *keyword* through the full Script Intelligence
    pipeline (outline → hook selection → draft → retention pass → voice
    pass → fact-check) and persist it to *output_path*.
    Returns the script text (reads cache if the file already exists).
    """
    if output_path.exists():
        logger.info(f"Script cache hit → {output_path}")
        return output_path.read_text(encoding="utf-8")

    logger.info(f"Generating script for: '{keyword}'")
    slug = output_path.parent.name

    # ── Stage 1: outline (information hierarchy + curiosity loops + scenes) ──
    outline = build_outline(keyword, slug=slug)
    outline_block = _outline_to_block(outline)
    if outline:
        # Kept for seo.py: real chapter titles come from the outline sections.
        try:
            _atomic_write_text(output_path.parent / "outline.json",
                               json.dumps(outline, indent=2, ensure_ascii=False))
        except Exception:
            pass

    # ── Hook Optimizer (staged separately in hooks.py) ────────────────────────
    hook_section = _HOOK_SECTION_FORMULA.format(minutes=TARGET_WORD_COUNT // 150)
    try:
        import hooks as _hooks
        hook_result = _hooks.run_hook_engine(keyword, slug=slug)
        top = hook_result.get("top", [])
        if top:
            hook_section = _HOOK_SECTION_CHOSEN.format(
                n_hooks=hook_result.get("all_count", len(top)),
                chosen_hook=top[0]["content"],
            )
    except Exception as exc:
        logger.warning(f"Hook Optimizer unavailable, falling back to inline hook: {exc}")

    # ── Stage 2: draft ─────────────────────────────────────────────────────────
    script_text = _generate_draft(keyword, hook_section, outline_block, slug)

    # ── Stage 3: retention optimization ────────────────────────────────────────
    script_text = retention_optimization_pass(script_text, keyword, slug=slug)

    # ── Stage 4: voice optimization ────────────────────────────────────────────
    script_text = voice_optimization_pass(script_text, slug=slug)

    # ── Stage 5: fact verification (flags only, never blocks) ─────────────────
    flags = fact_check_pass(script_text, keyword, slug=slug)
    if flags:
        logger.warning(f"Fact-check flagged {len(flags)} claim(s) in '{keyword}': "
                        + "; ".join(f"[{f.get('confidence')}] {f.get('claim')}" for f in flags))
        try:
            fact_check_path = output_path.parent / "fact_check.json"
            _atomic_write_text(fact_check_path, json.dumps(flags, indent=2, ensure_ascii=False))
        except Exception:
            pass

    word_count = len(script_text.split())
    if word_count > TARGET_WORD_COUNT * 1.3:
        logger.warning(
            f"Script for '{keyword}' is {word_count:,} words — "
            f"{word_count / TARGET_WORD_COUNT:.1f}x the {TARGET_WORD_COUNT}-word target "
            f"({TARGET_WORD_COUNT // 150} min). Check the draft/retention prompts if this recurs."
        )
    output_path.write_text(script_text, encoding="utf-8")
    logger.info(f"Script saved ({word_count:,} words, {len(flags)} fact-check flag(s)) → {output_path}")

    try:
        import memory as _mem
        _mem.remember_script(slug, script_text)
    except Exception:
        pass

    return script_text
