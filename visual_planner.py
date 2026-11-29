"""
Dynamic Visual Engine — per-segment visual planning.

Why this exists
----------------
Root cause #2 in the v2 audit, and the piece explicitly called out as v2's
biggest weakness: script.py writes a `[VISUAL: ...]` cue for every scene,
but nothing downstream ever read them. visuals.py downloaded one flat pool
of ~12 generic clips for the whole keyword, and assemble.py looped that same
pool for the entire runtime — a 10-minute video playing disconnected stock
footage against narration it has no relationship to.

This module builds a per-segment plan directly from the script's own
[VISUAL:] cues: each segment gets a specific, searchable stock-footage
query plus supporting creative direction (motion graphics / screen-recording
/ animation ideas, camera movement, transition, subtitle emphasis, visual
emotion) — everything a human editor would want before cutting the scene.
Segment start/end timestamps are computed from cumulative word count at
150 wpm (the same "compute, don't hallucinate" approach seo.py already uses
for chapter timestamps), never guessed by the LLM.

visuals.py and assemble.py consume this plan (see download_clips_for_plan
and assemble_video_from_plan) to give every segment its own distinct clip,
trimmed to its own duration — no looping, no repeated clips.
"""
from __future__ import annotations

import json
import logging
import re

import anthropic

from config import ANTHROPIC_API_KEY, CLAUDE_MODEL, WORDS_PER_MINUTE

logger = logging.getLogger(__name__)

_CUE_RE = re.compile(r"\[VISUAL:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)
_HAIKU_MODEL = "claude-haiku-4-5-20251001"
_PLAN_BATCH_SIZE = 12   # segments per LLM call — keeps prompt + JSON response manageable


def split_into_segments(script_text: str) -> list[dict]:
    """
    Split narration into segments at each [VISUAL:] cue boundary. Each
    segment is the narration text between one cue and the next. Word
    positions are computed against the cue-stripped word stream so the
    resulting timestamps match what voice.py actually synthesizes.

    Falls back to paragraph splitting if the script has no cues at all
    (defensive — script.py's prompt always asks for them, but a script
    written or edited by hand might not have any).
    """
    matches = list(_CUE_RE.finditer(script_text))
    if not matches:
        paras = [p.strip() for p in script_text.split("\n\n") if p.strip()]
        segments = []
        word_pos = 0
        for p in paras:
            words = p.split()
            segments.append({"cue": "", "narration": p,
                              "word_start": word_pos, "word_end": word_pos + len(words)})
            word_pos += len(words)
        return segments

    segments = []
    word_pos = 0
    for i, m in enumerate(matches):
        cue_text = m.group(1).strip()
        seg_start = m.end()
        seg_end = matches[i + 1].start() if i + 1 < len(matches) else len(script_text)
        narration_chunk = _CUE_RE.sub("", script_text[seg_start:seg_end]).strip()
        words = narration_chunk.split()
        if not words:
            continue   # a cue with no narration before the next one — nothing to time
        segments.append({
            "cue": cue_text, "narration": narration_chunk,
            "word_start": word_pos, "word_end": word_pos + len(words),
        })
        word_pos += len(words)
    return segments


def _words_to_seconds(word_count: int) -> float:
    return round(word_count / WORDS_PER_MINUTE * 60, 2)


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)


def _log_cost(stage: str, model: str, usage, slug: str = "", keyword: str = "") -> None:
    try:
        from cost_tracker import log_usage
        log_usage(stage, model, usage.input_tokens, usage.output_tokens, slug=slug, keyword=keyword)
    except Exception:
        pass


def _plan_batch(segments: list[dict], keyword: str, slug: str = "") -> list[dict]:
    """One LLM call: per-segment creative direction for a batch of segments."""
    if not ANTHROPIC_API_KEY or not segments:
        return [{} for _ in segments]

    seg_summaries = [
        {"index": i, "cue": s["cue"], "narration": s["narration"][:280]}
        for i, s in enumerate(segments)
    ]
    prompt = f"""You are a video editor planning shots for a YouTube video about: "{keyword}"

For each narration segment below, provide specific visual direction. Segments:
{json.dumps(seg_summaries, indent=2)}

For EACH segment (by index), return:
  visual_keywords        3-5 concrete, searchable keywords (subject, action, setting)
  stock_footage_query    one specific stock-footage search phrase — name the
                          actual subject/action/setting (e.g. "hands typing
                          laptop code closeup"), never a generic phrase like
                          "tech background"
  motion_graphics_idea    a specific on-screen graphic/text-overlay idea if
                          relevant to this segment, else ""
  screen_recording_idea   a specific screen-recording idea if this segment
                          references software/an app/a website, else ""
  animation_idea          a specific simple animation idea (animated arrow,
                          counter, chart) if relevant, else ""
  camera_movement         one of: static, slow_zoom_in, slow_zoom_out
  transition              one of: cut, fade, slide, zoom_cut — how this
                          segment enters from the previous one
  subtitle_emphasis       the single word or short phrase in this segment's
                          narration that should be visually emphasized in
                          captions, or ""
  visual_emotion          one word: the emotional tone this shot should
                          carry (e.g. curious, urgent, reassuring, excited)

Return ONLY JSON, no markdown:
{{"segments": [{{"index": 0, "visual_keywords": ["..."], "stock_footage_query": "...",
"motion_graphics_idea": "...", "screen_recording_idea": "...", "animation_idea": "...",
"camera_movement": "...", "transition": "...", "subtitle_emphasis": "...",
"visual_emotion": "..."}}]}}"""
    try:
        client = _client()
        message = client.messages.create(
            model=_HAIKU_MODEL, max_tokens=4000,
            messages=[{"role": "user", "content": prompt}],
        )
        _log_cost("visual_plan", _HAIKU_MODEL, message.usage, slug=slug, keyword=keyword)
        raw = message.content[0].text.strip()
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        parsed = json.loads(m.group()) if m else {}
        from llm_json import as_index
        by_index = {as_index(row.get("index")): row
                    for row in parsed.get("segments", []) if isinstance(row, dict)}
        return [by_index.get(i, {}) for i in range(len(segments))]
    except Exception as exc:
        logger.warning(f"Visual plan batch failed: {exc}")
        return [{} for _ in segments]


def build_visual_plan(script_text: str, keyword: str, slug: str = "") -> list[dict]:
    """
    Full per-segment visual plan for a script: creative direction plus
    computed start/end timestamps. Each returned dict has:
      narration, cue, start_s, end_s, duration_s, visual_keywords,
      stock_footage_query, motion_graphics_idea, screen_recording_idea,
      animation_idea, camera_movement, transition, subtitle_emphasis,
      visual_emotion.
    Returns [] if the script has no usable segments at all.
    """
    segments = split_into_segments(script_text)
    if not segments:
        return []

    plans: list[dict] = []
    for i in range(0, len(segments), _PLAN_BATCH_SIZE):
        batch = segments[i:i + _PLAN_BATCH_SIZE]
        directions = _plan_batch(batch, keyword, slug=slug)
        for seg, direction in zip(batch, directions):
            start_s = _words_to_seconds(seg["word_start"])
            end_s = _words_to_seconds(seg["word_end"])
            plans.append({
                "narration": seg["narration"],
                "cue": seg["cue"],
                "start_s": start_s,
                "end_s": max(end_s, start_s + 1.0),
                "duration_s": max(end_s - start_s, 1.0),
                "visual_keywords": direction.get("visual_keywords", []),
                "stock_footage_query": direction.get("stock_footage_query") or seg["cue"] or keyword,
                "motion_graphics_idea": direction.get("motion_graphics_idea", ""),
                "screen_recording_idea": direction.get("screen_recording_idea", ""),
                "animation_idea": direction.get("animation_idea", ""),
                "camera_movement": direction.get("camera_movement", "static"),
                "transition": direction.get("transition", "cut"),
                "subtitle_emphasis": direction.get("subtitle_emphasis", ""),
                "visual_emotion": direction.get("visual_emotion", ""),
            })
    total_s = plans[-1]["end_s"] if plans else 0
    logger.info(f"Visual Planner: built {len(plans)} segment plans covering {total_s:.0f}s")
    return plans
