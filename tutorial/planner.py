"""
Lesson planner: Claude writes the whole tutorial as structured data.

A lesson is a list of segments. Each segment is one slide on screen plus the
narration spoken over it:

  intro     – what you'll build / learn, and why it matters (real-world use)
  concept   – one idea explained simply, with 2-4 short bullet points
  code      – a code block, revealed step by step while it is explained
  steps     – a numbered how-to (click here, then there…)
  tip       – a best practice or common mistake to avoid
  practice  – "Your turn!" task + a short pause for the viewer to try
  quiz      – one multiple-choice question; the answer is revealed after a pause
  recap     – the 3-5 key takeaways
  outro     – what to learn next + subscribe

Narration and on-screen text are in the chosen language (English or Bangla);
code, file names and technical keywords stay in English. Without Claude a
small local template lesson is produced so the pipeline can still be tested.
"""
from __future__ import annotations

import logging
import random
import re

logger = logging.getLogger("tutorial.planner")

KINDS = ["intro", "concept", "code", "steps", "tip", "practice", "quiz", "recap", "outro"]
CODE_LANGS = ["html", "css", "javascript", "jsx", "typescript", "php", "python", "sql", "bash", "json", "text"]

SYSTEM = (
    "You are the lead instructor of a coding-tutorial YouTube channel. Your style is professional, friendly, "
    "educational, practical, beginner-friendly, engaging and technically accurate. You explain complex coding "
    "concepts in simple language, focus on real-world examples, step-by-step demonstrations and practical "
    "solutions, and avoid unnecessary jargon (when a technical term is needed, explain it in one short phrase). "
    "All code you show is correct, modern, secure and actually runs. Answer only with the requested JSON."
)

LESSON_SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {"type": "string"},
        "title": {"type": "string"},
        "level": {"type": "string", "enum": ["beginner", "intermediate", "advanced"]},
        "summary": {"type": "string"},
        "segments": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": KINDS},
                "heading": {"type": "string"},
                "narration": {"type": "string"},
                "bullets": {"type": "array", "items": {"type": "string"}},
                "code_language": {"type": "string", "enum": CODE_LANGS},
                "code_filename": {"type": "string"},
                "code": {"type": "string"},
                "highlight_lines": {"type": "array", "items": {"type": "integer"}},
                "image_query": {"type": "string"},
                "quiz_question": {"type": "string"},
                "quiz_options": {"type": "array", "items": {"type": "string"}},
                "quiz_answer": {"type": "integer"},
            },
            "required": ["kind", "heading", "narration", "bullets", "code_language", "code_filename", "code",
                         "highlight_lines", "image_query", "quiz_question", "quiz_options", "quiz_answer"],
            "additionalProperties": False,
        }},
        "thumbnail_text": {"type": "string"},
        "thumbnail_sub": {"type": "string"},
        "thumbnail_badge": {"type": "string"},
        "seo_title": {"type": "string"},
        "seo_description": {"type": "string"},
        "seo_tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["topic", "title", "level", "summary", "segments", "thumbnail_text", "thumbnail_sub",
                 "thumbnail_badge", "seo_title", "seo_description", "seo_tags"],
    "additionalProperties": False,
}


def _language_rules(lang: str) -> str:
    if lang == "bn":
        return ("LANGUAGE: Write ALL narration, headings, bullets, quiz text, thumbnail text and the SEO title/"
                "description in natural, simple Bangla (বাংলা) the way Bangladeshi developers really talk: keep "
                "technical terms in English letters (WordPress, plugin, function, variable, React component…), "
                "explain them in Bangla. Code, code comments and file names stay in English. SEO tags: mix Bangla "
                "and English search phrases (e.g. 'wordpress tutorial bangla').")
    return ("LANGUAGE: Write everything in clear, simple international English (short sentences, no idioms) so "
            "non-native speakers understand. Code and comments in English.")


def write_lesson(topic: str | None, language: str, minutes: float, s, recent_titles: list[str],
                 slug: str = "tutorial") -> tuple[dict, str]:
    """Returns (lesson, by) where by is 'claude' or 'local'."""
    words = int(minutes * 140)                      # ~140 spoken words per minute for teaching
    try:
        import channels
        identity = channels.profile_brief("main")
    except Exception:
        identity = ""
    recent = "\n".join(f"- {t}" for t in recent_titles[-20:]) or "- (none yet)"
    prompt = (
        f"Create one complete coding tutorial video.\n\nCHANNEL IDENTITY:\n{identity}\n\n"
        f"TOPIC: {topic or 'Choose the most useful, high-demand topic for this channel audience right now that is NOT a repeat of the recent videos below. Prefer practical, searchable how-tos (WordPress, WooCommerce, Elementor Pro, PHP, JavaScript, HTML/CSS, React, full-stack, plugin development, AI tools for developers, freelancing).'}\n"
        f"Recent videos (do not repeat):\n{recent}\n\n"
        f"LENGTH: about {minutes:.0f} minutes = about {words} words of narration in total.\n"
        f"{_language_rules(language)}\n\n"
        "STRUCTURE (8-20 segments): start with 'intro' (what we build + a real-world use), then teach in small "
        "steps mixing 'concept', 'code' and 'steps' segments, add 1-2 'tip' segments (best practice / common "
        "mistake), at least one 'practice' (a small task the viewer tries now) and one 'quiz', then 'recap' and "
        "'outro' (next video idea + ask to subscribe).\n"
        "SEGMENT RULES:\n"
        "- narration: what the instructor SAYS, conversational and warm, 40-160 words per segment; refer to what "
        "is on screen ('look at line 3'). Never read code character by character — explain what it does.\n"
        "- heading: max 50 characters. bullets: 0-4 short points (max 60 characters each) for concept/tip/recap/"
        "steps (steps = the numbered actions).\n"
        "- code segments: code_language + code_filename + code (max 16 lines, max 64 characters per line so it "
        "is readable on a phone; correct and runnable, small and focused; split longer code into several code "
        "segments that build on each other); "
        "highlight_lines = the 1-based lines the narration focuses on. Other kinds: code '' and code_language 'text'.\n"
        "- image_query: for intro/concept/tip slides a 2-4 word English stock-photo search for a REAL object or "
        "scene that illustrates the idea (e.g. 'online shop laptop', 'developer desk code'); '' otherwise.\n"
        "- quiz: quiz_question + 3-4 quiz_options + quiz_answer (0-based index); narration asks the question "
        "and then explains the right answer. Other kinds: '' / [] / 0.\n"
        "THUMBNAIL: thumbnail_text 2-4 punchy words (e.g. 'WOOCOMMERCE IN 10 MIN'), thumbnail_sub max 40 "
        "characters, thumbnail_badge 1-2 words (e.g. 'BEGINNER', 'STEP BY STEP').\n"
        "SEO: seo_title max 90 characters, main search phrase first; seo_description 3-5 sentences (what they "
        "will learn, who it's for), no links; seo_tags 12-18 search phrases."
    )
    try:
        from claude_json import ClaudeUnavailable, ask_json
        if not getattr(s, "use_claude", True):
            raise ClaudeUnavailable("Claude disabled in Tutorial settings")
        data = ask_json(LESSON_SCHEMA, prompt, "tutorial_plan", SYSTEM, "high",
                        model=getattr(s, "claude_model", "") or "claude-opus-5-5", max_tokens=32000, keyword=slug)
        lesson = clean_lesson(data, language)
        if lesson:
            return lesson, "claude"
    except Exception as exc:
        logger.warning(f"Claude lesson planning unavailable ({exc}) — using the local template")
    return local_lesson(topic, language), "local"


def _txt(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def clean_lesson(data: dict, language: str) -> dict | None:
    """Validate and clamp Claude's lesson. None if nothing usable is left."""
    segs = []
    for it in (data.get("segments") or [])[:24]:
        kind = it.get("kind") if it.get("kind") in KINDS else "concept"
        narration = _txt(it.get("narration"), 1600)
        if len(narration.split()) < 4:
            continue
        code = str(it.get("code") or "").replace("\t", "    ").rstrip()
        lines = [ln[:90] for ln in code.splitlines()][:26]
        seg = {
            "kind": kind if (kind != "code" or lines) else "concept",
            "heading": _txt(it.get("heading"), 70),
            "narration": narration,
            "bullets": [_txt(b, 90) for b in (it.get("bullets") or []) if _txt(b, 90)][:5],
            "code_language": it.get("code_language") if it.get("code_language") in CODE_LANGS else "text",
            "code_filename": _txt(it.get("code_filename"), 40),
            "code": "\n".join(lines),
            "highlight_lines": [int(n) for n in (it.get("highlight_lines") or [])
                                if isinstance(n, (int, float)) and 1 <= int(n) <= len(lines)][:8],
            "image_query": _txt(it.get("image_query"), 60),
        }
        if kind == "quiz":
            opts = [_txt(o, 80) for o in (it.get("quiz_options") or []) if _txt(o, 80)][:4]
            ans = int(it.get("quiz_answer") or 0)
            if len(opts) < 2:
                seg["kind"] = "concept"
            else:
                seg.update(quiz_question=_txt(it.get("quiz_question"), 140) or seg["heading"],
                           quiz_options=opts, quiz_answer=ans if 0 <= ans < len(opts) else 0)
        segs.append(seg)
    if len(segs) < 4:
        return None
    return {
        "topic": _txt(data.get("topic"), 120), "title": _txt(data.get("title"), 120),
        "level": data.get("level") if data.get("level") in ("beginner", "intermediate", "advanced") else "beginner",
        "summary": _txt(data.get("summary"), 600), "language": language, "segments": segs,
        "thumbnail_text": _txt(data.get("thumbnail_text"), 40) or _txt(data.get("title"), 40),
        "thumbnail_sub": _txt(data.get("thumbnail_sub"), 50),
        "thumbnail_badge": _txt(data.get("thumbnail_badge"), 20).upper() or "STEP BY STEP",
        "seo": {"title": _txt(data.get("seo_title"), 95) or _txt(data.get("title"), 95),
                "description": str(data.get("seo_description") or "").strip()[:3000],
                "tags": [_txt(t, 60) for t in (data.get("seo_tags") or []) if _txt(t, 60)][:20]},
    }


def local_lesson(topic: str | None, language: str) -> dict:
    """A small but complete lesson used when Claude is unavailable (keeps the pipeline testable)."""
    topic = topic or random.choice(["HTML basics", "JavaScript variables", "CSS flexbox"])
    bn = language == "bn"
    T = (lambda en, b: b) if bn else (lambda en, b: en)
    return {
        "topic": topic, "title": T(f"{topic} for Beginners", f"{topic} — একদম শুরু থেকে"), "level": "beginner",
        "summary": "", "language": language,
        "segments": [
            {"kind": "intro", "heading": T(f"Learn {topic}", f"{topic} শিখুন"), "bullets": [], "code": "",
             "code_language": "text", "code_filename": "", "highlight_lines": [], "image_query": "developer laptop code",
             "narration": T(f"Welcome! In this short lesson you will learn {topic} step by step, with a real example.",
                            f"স্বাগতম! এই ছোট লেসনে আমরা ধাপে ধাপে {topic} শিখব, একটি বাস্তব উদাহরণসহ।")},
            {"kind": "code", "heading": T("Your first page", "আপনার প্রথম পেজ"), "bullets": [],
             "code_language": "html", "code_filename": "index.html", "highlight_lines": [5],
             "code": "<!DOCTYPE html>\n<html>\n  <head><title>Hello</title></head>\n  <body>\n    <h1>Hello, world!</h1>\n  </body>\n</html>",
             "image_query": "",
             "narration": T("Here is a complete web page. Line five shows a big heading in the browser.",
                            "এটি একটি সম্পূর্ণ web page। পাঁচ নম্বর লাইনে একটি বড় heading দেখা যাবে browser-এ।")},
            {"kind": "practice", "heading": T("Your turn!", "এবার আপনার পালা!"),
             "bullets": [T("Change the heading text", "heading-এর লেখাটি বদলান")], "code": "", "code_language": "text",
             "code_filename": "", "highlight_lines": [], "image_query": "",
             "narration": T("Your turn: change the heading to your own name and refresh the browser.",
                            "এবার আপনার পালা: heading-এ নিজের নাম লিখে browser refresh করুন।")},
            {"kind": "recap", "heading": T("Recap", "সংক্ষেপে"),
             "bullets": [T("A page starts with <!DOCTYPE html>", "পেজ শুরু হয় <!DOCTYPE html> দিয়ে"),
                         T("Content goes inside <body>", "কনটেন্ট থাকে <body>-এর ভেতরে")],
             "code": "", "code_language": "text", "code_filename": "", "highlight_lines": [], "image_query": "",
             "narration": T("Great job! You built your first page. Subscribe for the next lesson.",
                            "দারুণ! আপনি প্রথম পেজ বানিয়ে ফেলেছেন। পরের লেসনের জন্য subscribe করুন।")},
        ],
        "thumbnail_text": topic.upper()[:30], "thumbnail_sub": T("Step by step for beginners", "ধাপে ধাপে, একদম সহজে"),
        "thumbnail_badge": "BEGINNER",
        "seo": {"title": T(f"{topic} Tutorial for Beginners", f"{topic} Tutorial Bangla"), "description": "",
                "tags": [topic.lower(), "coding for beginners", "web development tutorial"]},
    }
