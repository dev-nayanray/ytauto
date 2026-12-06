"""
Per-video SEO score (0-100) for meditation videos, and the repair that brings it to 100.

Every point is a concrete, checkable rule taken from how YouTube search and the top channels in the
niche work (title length and keyword position, a long keyword-rich description, chapters, hashtags,
a full tag budget, a playlist, a title that is new for the channel, and no false or medical claims).

  score_metadata(meta, ctx)  -> {"score", "checks": [{id, label, points, max, ok, tip}], "grade"}
  complete_metadata(meta, ctx) -> meta with every rule that can be fixed without inventing facts fixed
"""
from __future__ import annotations

import difflib
import re

TITLE_MIN, TITLE_MAX = 45, 90       # YouTube shows ~70 characters; 100 is the hard limit
DESC_GOOD = 1500                    # characters: long enough for search to understand the video
TAGS_MIN_CHARS, TAGS_MAX_CHARS = 300, 500   # YouTube's tag budget is 500 characters
HASHTAGS = (3, 5)

# Claims that are false for these videos, or not allowed for them.
_FALSE_CLAIMS = [
    (re.compile(r"\bHDR\b"), "HDR (the videos are SDR)"),
    (re.compile(r"\b8K\b"), "8K"),
]   # medical claims are content_policy's job (it knows the disclaimer is allowed)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def keyword_in(keyword: str, text: str) -> bool:
    """True when most (2/3) of the keyword's words appear in *text*."""
    kw = [w for w in _words(keyword) if len(w) > 2]
    if not kw:
        return True
    have = set(_words(text))
    return sum(w in have or w.rstrip("s") in have for w in kw) / len(kw) >= 0.66


def primary_keyword(ctx: dict) -> str:
    kws = [k for k in ctx.get("keywords") or [] if isinstance(k, str) and k.strip()]
    return (kws[0] if kws else ctx.get("theme_label") or "").strip()


def _chapter_lines(desc: str) -> list[str]:
    return re.findall(r"(?m)^\s*(\d{1,2}:\d{2}(?::\d{2})?)\s+\S", desc or "")


def _hashtags(desc: str) -> list[str]:
    return re.findall(r"(?<!\w)#[A-Za-z0-9_]+", desc or "")


def tag_chars(tags: list[str]) -> int:
    # YouTube counts a tag with a space as if it were quoted (+2) and a comma between tags
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


# Things a title / description / tag may only name when the video really has them:
# (name, claim pattern, evidence pattern, where the evidence must be: "visual", "audio" or "any").
SUBJECTS = [
    ("aurora / northern lights", r"\baurora|\bnorthern lights", r"aurora|northern lights", "visual"),
    ("lake", r"\blakes?\b", r"\blakes?\b", "visual"),
    ("waterfall", r"\bwaterfalls?\b", r"waterfall", "visual"),
    ("mountains", r"\bmountains?\b", r"mountain|\bpeaks?\b|alps|summit|ridge", "visual"),
    ("snow", r"\bsnow(y|fall|ing|flakes?)?\b", r"snow|frost|\bice\b|\bicy\b|blizzard", "visual"),
    ("candles", r"\bcandle(s|light|lit)?\b", r"candle", "visual"),
    ("festive lights", r"\b(festive|christmas|fairy|holiday) lights\b", r"festive|christmas|fairy|string lights", "visual"),
    ("cabin", r"\bcabins?\b", r"cabin|cottage|chalet|\bhut\b|wooden house|log house|lodge", "visual"),
    ("forest", r"\bforests?\b|\bwoods\b", r"forest|woods|trees|pine|foliage|jungle", "visual"),
    ("stars / milky way", r"\bmilky way\b|\bstarry\b|\bstars\b", r"\bstar|milky way|night sky", "visual"),
    ("moon", r"\bmoon(lit|light)?\b", r"\bmoon", "visual"),
    ("city", r"\bcity\b", r"city|street|urban", "visual"),
    ("ocean / beach", r"\b(ocean|seaside|beach|coast(al)?)\b|\bsea\b", r"ocean|\bsea\b|beach|coast|shore|\bwaves?\b", "any"),
    ("rain", r"\brain(y|fall|drops?)?\b", r"\brain", "any"),
    ("fireplace", r"\bfireplace\b|\bfire\b", r"fire|flame|stove", "any"),
    ("crackling fire sound", r"\bcrackl", r"fire|crackl", "audio"),
    ("thunder", r"\bthunder(storm)?s?\b", r"thunder", "audio"),
    ("piano", r"\bpiano\b", r"piano", "audio"),
    ("birdsong", r"\bbird(s|song)?\b", r"bird", "audio"),
    ("singing bowls", r"\b(singing|tibetan) bowls?\b", r"bowl", "audio"),
    ("handpan", r"\bhandpan\b", r"handpan", "audio"),
    ("guitar", r"\bguitar\b", r"guitar", "audio"),
    ("harp", r"\bharp\b", r"harp", "audio"),
    ("cello", r"\bcello\b", r"cello", "audio"),
    ("flute", r"\bflute\b", r"flute|shakuhachi|bansuri|\bney\b", "audio"),
    ("kalimba", r"\bkalimba\b", r"kalimba", "audio"),
]
_NEGATION = re.compile(r"\b(no|without|not|never|free of|instead of)\b[\w\s,'-]{0,20}$", re.I)


def unsupported_subjects(text: str, visual: str, audio: str) -> list[str]:
    """Subjects *text* names that the footage (*visual*) / soundtrack (*audio*) do not have.
    'no thunder' or 'without birds' is not a claim, and neither is a web address (credit links)."""
    text = re.sub(r"https?://\S+", " ", text or "")
    out = []
    for name, claim, evidence, where in SUBJECTS:
        named = False
        for m in re.finditer(claim, text or "", re.I):
            if not _NEGATION.search((text or "")[max(0, m.start() - 30):m.start()]):
                named = True
                break
        if not named:
            continue
        pool = {"visual": visual, "audio": audio, "any": f"{visual} {audio}"}[where]
        if not re.search(evidence, pool or "", re.I):
            out.append(f"{name} (not in the {'footage' if where == 'visual' else 'audio' if where == 'audio' else 'video'})")
    return out


def is_true(text: str, ctx: dict) -> bool:
    """False when *text* names something the video doesn't have (only judged when the evidence is known)."""
    if "evidence_visual" not in ctx and "evidence_audio" not in ctx:
        return True
    return not unsupported_subjects(text, ctx.get("evidence_visual") or "", ctx.get("evidence_audio") or "")


_NEUTRAL_CHAPTERS = ["Settling in", "Slow and steady", "Deeper calm", "Quiet stillness", "Resting easy",
                     "Into the night", "Gentle drift", "Until morning"]


def fix_chapters(desc: str, ctx: dict) -> str:
    """Rename chapter lines that name something the video doesn't have after what is really on screen."""
    if "evidence_visual" not in ctx and "evidence_audio" not in ctx:
        return desc
    seen = [str(x) for x in ctx.get("on_screen") or [] if x and is_true(str(x), ctx)]
    used: set[str] = set()

    def new_title(i: int) -> str:
        for cand in [*seen[i:], *seen[:i], *_NEUTRAL_CHAPTERS]:
            name = " ".join(cand.split()[:6])[:40].strip(" ,.")
            name = name[:1].upper() + name[1:]
            if name and name.lower() not in used:
                used.add(name.lower())
                return name
        return "Quiet rest"

    lines = desc.split("\n")
    n = 0
    for i, line in enumerate(lines):
        m = re.match(r"^(\s*\d{1,2}:\d{2}(?::\d{2})?\s+)(.+)$", line)
        if not m:
            continue
        if not is_true(m.group(2), ctx):
            lines[i] = m.group(1) + new_title(n)
        else:
            used.add(m.group(2).strip().lower())
        n += 1
    return "\n".join(lines)


def _false_claims(text: str, ctx: dict) -> list[str]:
    found = [name for rx, name in _FALSE_CLAIMS if rx.search(text or "")]
    if "evidence_visual" in ctx or "evidence_audio" in ctx:
        found += unsupported_subjects(text, ctx.get("evidence_visual") or "", ctx.get("evidence_audio") or "")
    for word in ctx.get("forbidden_words") or []:
        if re.search(rf"\b{re.escape(word)}\b", text or "", re.I):
            found.append(word)
    try:
        import content_policy
        res = content_policy.check_text(text or "")
        if not res.ok:
            found += [reason for _, reason in res.issues]
    except Exception:
        pass
    return found


def score_metadata(meta: dict, ctx: dict) -> dict:
    """
    *meta*: {"title", "description", "tags", "playlist"}.
    *ctx*: {"keywords": [...], "theme_label", "length_text", "recent_titles": [...], "forbidden_words": [...]}.
    """
    title = str(meta.get("title") or "")
    desc = str(meta.get("description") or "")
    tags = [str(t) for t in meta.get("tags") or [] if str(t).strip()]
    kw = primary_keyword(ctx)
    length_text = ctx.get("length_text") or ""
    similar = max((difflib.SequenceMatcher(None, title.lower(), str(t).lower()).ratio()
                   for t in ctx.get("recent_titles") or [] if t and str(t) != title), default=0.0)
    chapters = _chapter_lines(desc)
    tags_n = tag_chars(tags)
    hashtags = _hashtags(desc)
    claims = _false_claims(" ".join([title, desc, " ".join(tags)]), ctx)
    checks = [
        ("title_length", f"Title {TITLE_MIN}-{TITLE_MAX} characters", 10, TITLE_MIN <= len(title) <= TITLE_MAX,
         f"title is {len(title)} characters"),
        ("title_keyword", "Main search phrase at the start of the title", 10,
         keyword_in(kw, title[:45]), f"put '{kw}' in the first words of the title"),
        ("title_length_text", "Video length in the title", 5, not length_text or length_text.lower() in title.lower(),
         f"add '{length_text}' to the title"),
        ("title_unique", "Title is new for the channel", 10, similar < 0.75,
         f"title is {similar:.0%} like an earlier one"),
        ("desc_length", f"Description at least {DESC_GOOD} characters", 10, len(desc) >= DESC_GOOD,
         f"description is {len(desc)} characters"),
        ("desc_keyword", "Main search phrase in the first 150 characters", 10, keyword_in(kw, desc[:150]),
         f"use '{kw}' in the first sentence"),
        ("chapters", "Chapters (3 or more, first at 0:00)", 10,
         len(chapters) >= 3 and chapters[0] in ("0:00", "00:00"), "add timestamped chapters starting at 0:00"),
        ("hashtags", f"{HASHTAGS[0]}-{HASHTAGS[1]} hashtags", 5, HASHTAGS[0] <= len(hashtags) <= HASHTAGS[1],
         f"{len(hashtags)} hashtags"),
        ("tags_budget", f"Tags use {TAGS_MIN_CHARS}-{TAGS_MAX_CHARS} characters", 10,
         TAGS_MIN_CHARS <= tags_n <= TAGS_MAX_CHARS, f"tags use {tags_n} characters"),
        ("tags_keyword", "Main search phrase is a tag", 5,
         any(keyword_in(kw, t) and keyword_in(t, kw) for t in tags) if kw else True, f"add the tag '{kw}'"),
        ("playlist", "Added to a playlist", 5, bool(meta.get("playlist")), "choose a playlist"),
        ("truthful", "No false or medical claims", 10, not claims, "remove: " + ", ".join(claims)),
    ]
    out = [{"id": i, "label": label, "max": pts, "points": pts if ok else 0, "ok": bool(ok),
            "tip": "" if ok else tip} for i, label, pts, ok, tip in checks]
    score = sum(c["points"] for c in out)
    return {"score": score, "grade": "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D",
            "checks": out}


# ── repair ──────────────────────────────────────────────────────────────────────

def _dedupe(items) -> list[str]:
    seen, out = set(), []
    for t in items:
        t = " ".join(str(t).split()).strip(" ,#")
        if t and t.lower() not in seen and "<" not in t and ">" not in t:
            seen.add(t.lower())
            out.append(t)
    return out


def fit_tags(tags: list[str], extra: list[str]) -> list[str]:
    """Tags filled from *extra* up to the 500-character budget, never over it."""
    out: list[str] = []
    for t in _dedupe([*tags, *extra]):
        t = t[:60]
        if tag_chars(out + [t]) <= TAGS_MAX_CHARS:
            out.append(t)
    return out


def _fix_title(title: str, kw: str, length_text: str, subjects: list[str] | None = None) -> str:
    title = " ".join(title.split())
    for rx, _ in _FALSE_CLAIMS[:2]:
        title = " ".join(rx.sub("", title).split())
    if length_text:                                   # the length goes last, added again below
        title = re.sub(rf"\s*[|\-]?\s*{re.escape(length_text)}\s*$", "", title, flags=re.I).strip()
    if length_text and length_text.lower() not in title.lower():
        title = f"{title} | {length_text}"
    if kw and not keyword_in(kw, title[:45]):
        title = f"{kw.title()} - {title}"
    for subject in subjects or []:                    # too short: name what is really on screen
        if len(title) >= TITLE_MIN:
            break
        head, sep, tail = title.rpartition(" | ")
        head, tail = (head, tail) if sep else (title, "")
        longer = f"{head} with {subject.title()}" + (f" | {tail}" if tail else "")
        if len(longer) <= TITLE_MAX:
            title = longer
    while len(title) > TITLE_MAX and " " in title:          # trim from the middle part, keep the length
        head, _, tail = title.rpartition(" | ")
        if head and len(tail) < 20:
            head = head.rsplit(" ", 1)[0]
            title = f"{head} | {tail}"
        else:
            title = title.rsplit(" ", 1)[0]
    return title.strip(" -|")


def complete_metadata(meta: dict, ctx: dict) -> dict:
    """
    Fix every rule that can be fixed from facts already known: the length in the title, the keyword up
    front, false words removed, the keyword in the first lines of the description, a longer description
    built from the video's real content, hashtags, the tag budget and the playlist. Nothing new is claimed.
    """
    meta = dict(meta)
    kw = primary_keyword(ctx)
    length_text = ctx.get("length_text") or ""
    on_screen = [str(x) for x in ctx.get("on_screen") or [] if x]
    meta["title"] = _fix_title(str(meta.get("title") or ctx.get("theme_label") or ""), kw, length_text,
                               sorted(on_screen[:6], key=len))
    desc = fix_chapters(str(meta.get("description") or ""), ctx)
    for rx, _ in _FALSE_CLAIMS[:2]:
        desc = rx.sub("", desc)
    if kw and not keyword_in(kw, desc[:150]):
        desc = f"{kw[:1].upper()}{kw[1:]} - {length_text or 'a long'} calm, uninterrupted session.\n\n{desc}"
    if len(desc) < DESC_GOOD:
        extra = []
        if on_screen:
            extra.append("What you will see:\n" + "\n".join(f"- {x[:1].upper()}{x[1:]}" for x in on_screen[:20]))
        if ctx.get("sound_line"):
            extra.append(f"What you will hear: {ctx['sound_line']}")
        uses = ctx.get("uses") or []
        if uses:
            extra.append("Perfect for: " + ", ".join(uses) + ".")
        more = [k for k in ctx.get("keywords") or [] if isinstance(k, str) and is_true(k, ctx)][1:8]
        if more:
            extra.append("You may also be looking for: " + ", ".join(more) + ".")
        extra.append("How to listen: lower the volume, dim the lights and let the sound play in the background; "
                     "it stays calm from the first minute to the last, with no sudden changes.")
        extra.append("If this helps you relax, subscribe and save it to a playlist so it is ready tonight.")
        head, sep, rest = desc.partition("\n\n")
        desc = head + "\n\n" + "\n\n".join(extra) + (sep + rest if rest else "")
    tags_have = _hashtags(desc)
    if len(tags_have) < HASHTAGS[0]:
        want = _dedupe([*tags_have, *(ctx.get("hashtags") or []), "#meditation", "#relaxing", "#sleepmusic"])
        add = [h if h.startswith("#") else "#" + h for h in want if h not in tags_have][:HASHTAGS[0] - len(tags_have)]
        desc = desc.rstrip() + "\n\n" + " ".join(add)
    elif len(tags_have) > HASHTAGS[1]:
        for h in tags_have[HASHTAGS[1]:]:
            desc = re.sub(rf"(?<!\w){re.escape(h)}(?!\w)\s?", "", desc, count=1)
    meta["description"] = desc.strip()
    pool = [t for t in meta.get("tags") or [] if is_true(str(t), ctx)]
    if kw:
        pool.insert(0, kw)
    extra = [t for t in [*(ctx.get("keywords") or []), *(ctx.get("extra_tags") or [])] if is_true(str(t), ctx)]
    meta["tags"] = fit_tags(pool, extra)
    if not meta.get("playlist") and ctx.get("playlist"):
        meta["playlist"] = ctx["playlist"]
    return meta
