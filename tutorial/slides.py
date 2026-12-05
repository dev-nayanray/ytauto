"""
Lesson slides: clean, modern, readable on a phone.

Every segment of the lesson becomes one or more full-HD frames (PIL):
  title/intro/concept/tip – heading + bullets, with a REAL photo card (Pexels)
  code     – an editor window with syntax highlighting (Pygments, One Dark colours)
             and line numbers; lines appear step by step, focus lines are highlighted
  steps    – numbered action list
  practice – "Your turn!" task with a countdown ring for the pause
  quiz     – question + A/B/C/D options, then the correct answer turns green
  recap    – checklist of takeaways
  outro    – thanks + subscribe card
Bangla text is shaped correctly (Pillow with libraqm + Nirmala UI); code is
always English (Consolas).
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W0, H0 = 1920, 1080
FONT_DIR = Path(r"C:\Windows\Fonts")
# Monospaced fonts for code, tried in order (Consolas on Windows, common Linux mono fonts elsewhere)
CODE_FONTS = [("consolab.ttf", "consola.ttf"), ("DejaVuSansMono-Bold.ttf", "DejaVuSansMono.ttf"),
              ("LiberationMono-Bold.ttf", "LiberationMono-Regular.ttf")]

# One Dark-ish palette
BG_TOP, BG_BOTTOM = (13, 17, 30), (20, 24, 40)
CARD = (27, 32, 50)
TEXT = (236, 239, 245)
MUTED = (150, 160, 182)
GREEN = (52, 211, 153)
RED = (248, 113, 113)
CODE_BG = (30, 34, 42)
CODE_GUTTER = (95, 104, 122)
TOKEN_COLORS = {
    "Keyword": (198, 120, 221), "Name.Function": (97, 175, 239), "Name.Class": (229, 192, 123),
    "Name.Tag": (224, 108, 117), "Name.Attribute": (209, 154, 102), "Name.Builtin": (86, 182, 194),
    "Name.Variable": (224, 108, 117), "Literal.String": (152, 195, 121), "Literal.Number": (209, 154, 102),
    "Comment": (127, 132, 142), "Operator": (86, 182, 194), "Punctuation": (171, 178, 191),
    "Name.Decorator": (97, 175, 239), "Literal": (209, 154, 102),
}


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except ValueError:
        return (245, 158, 11)


class Theme:
    def __init__(self, width: int, height: int, lang: str, accent: str, brand: str, right_reserve: int = 0):
        self.w, self.h, self.k = width, height, width / W0
        self.lang, self.accent, self.brand = lang, _hex(accent), brand
        # pixels kept free at the right edge (the role-play character panel); slides end before it
        self.right_reserve = max(0, int(right_reserve))
        self._cache: dict = {}

    @property
    def right(self) -> int:
        """Right edge available to slide content."""
        return self.w - self.right_reserve

    def px(self, v: float) -> int:
        return int(round(v * self.k))

    def font(self, size: int, weight: str = "regular", code: bool = False):
        key = (size, weight, code)
        if key not in self._cache:
            if code:
                for bold_name, regular_name in CODE_FONTS:
                    path = FONT_DIR / (bold_name if weight == "bold" else regular_name)
                    if path.exists():
                        break
                idx = 0
            elif self.lang == "bn":
                path, idx = FONT_DIR / "Nirmala.ttc", (1 if weight in ("bold", "semibold") else 0)
            else:
                path = FONT_DIR / {"bold": "segoeuib.ttf", "semibold": "seguisb.ttf"}.get(weight, "segoeui.ttf")
                idx = 0
            try:
                self._cache[key] = ImageFont.truetype(str(path), self.px(size), index=idx,
                                                      layout_engine=ImageFont.Layout.RAQM)
            except OSError:
                self._cache[key] = ImageFont.load_default(self.px(size))
        return self._cache[key]


# ── building blocks ─────────────────────────────────────────────────────────────

def _background(t: Theme) -> Image.Image:
    img = Image.new("RGB", (t.w, t.h), BG_TOP)
    top, bot = BG_TOP, BG_BOTTOM
    grad = Image.linear_gradient("L").resize((t.w, t.h))
    img = Image.composite(Image.new("RGB", (t.w, t.h), bot), Image.new("RGB", (t.w, t.h), top), grad)
    glow = Image.new("L", (t.w, t.h), 0)
    ImageDraw.Draw(glow).ellipse((t.w * 0.55, -t.h * 0.5, t.w * 1.4, t.h * 0.6), fill=60)
    glow = glow.filter(ImageFilter.GaussianBlur(t.px(160)))
    return Image.composite(Image.new("RGB", (t.w, t.h), t.accent), img, glow)


def _wrap(draw, text: str, font, max_w: float, max_lines: int = 6) -> list[str]:
    words, lines, line = text.split(), [], ""
    for w in words:
        trial = f"{line} {w}".strip()
        if line and draw.textlength(trial, font=font) > max_w:
            lines.append(line)
            line = w
        else:
            line = trial
    if line:
        lines.append(line)
    return lines[:max_lines]


def _chrome(img: Image.Image, t: Theme, kind_label: str, index: int, total: int) -> ImageDraw.ImageDraw:
    """Brand pill, segment label and progress bar shared by every slide."""
    d = ImageDraw.Draw(img, "RGBA")
    f = t.font(26, "bold")
    bx, by = t.px(60), t.px(42)
    label = t.brand or "Tutorial"
    tw = d.textlength(label, font=f)
    d.rounded_rectangle((bx, by, bx + tw + t.px(44), by + t.px(52)), radius=t.px(26), fill=(*t.accent, 255))
    d.text((bx + t.px(22), by + t.px(26)), label, font=f, fill=(15, 15, 20), anchor="lm")
    if kind_label:
        f2 = t.font(24, "semibold")
        x2 = bx + tw + t.px(64)
        lw = d.textlength(kind_label, font=f2)
        d.rounded_rectangle((x2, by, x2 + lw + t.px(36), by + t.px(52)), radius=t.px(26),
                            fill=(255, 255, 255, 22), outline=(255, 255, 255, 40))
        d.text((x2 + t.px(18), by + t.px(26)), kind_label, font=f2, fill=TEXT, anchor="lm")
    # progress
    y = t.h - t.px(14)
    d.rectangle((0, y, t.w, t.h), fill=(255, 255, 255, 18))
    d.rectangle((0, y, int(t.w * (index + 1) / max(1, total)), t.h), fill=(*t.accent, 255))
    return d


def _heading(d, t: Theme, text: str, y: int, size: int = 64, max_w: float | None = None) -> int:
    f = t.font(size, "bold")
    lines = _wrap(d, text, f, max_w or t.right - t.px(120), 2)
    for ln in lines:
        d.text((t.px(60), y), ln, font=f, fill=TEXT)
        y += int(f.size * 1.22)
    return y


def _bullets(d, t: Theme, items: list[str], x: int, y: int, max_w: float, size: int = 38,
             numbered: bool = False, check: bool = False) -> int:
    f = t.font(size)
    for i, b in enumerate(items):
        lines = _wrap(d, b, f, max_w - t.px(70), 3)
        cy = y + int(f.size * 0.62)
        r = t.px(22)
        if numbered:
            d.ellipse((x, cy - r, x + 2 * r, cy + r), fill=(*t.accent, 255))
            d.text((x + r, cy), str(i + 1), font=t.font(26, "bold"), fill=(15, 15, 20), anchor="mm")
        elif check:
            d.ellipse((x, cy - r, x + 2 * r, cy + r), fill=(*GREEN, 255))
            d.line((x + r * 0.55, cy, x + r * 0.9, cy + r * 0.4, x + r * 1.5, cy - r * 0.45),
                   fill=(15, 15, 20), width=t.px(5))
        else:
            d.ellipse((x + r * 0.6, cy - r * 0.4, x + r * 1.4, cy + r * 0.4), fill=(*t.accent, 255))
        for ln in lines:
            d.text((x + t.px(66), y), ln, font=f, fill=TEXT)
            y += int(f.size * 1.3)
        y += t.px(18)
    return y


def _photo_card(img: Image.Image, t: Theme, photo: Path | None, box: tuple[int, int, int, int]) -> None:
    if not photo or not Path(photo).exists():
        return
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    p = Image.open(photo).convert("RGB")
    s = max(bw / p.width, bh / p.height)
    p = p.resize((int(p.width * s + 1), int(p.height * s + 1)), Image.LANCZOS)
    l, tp = (p.width - bw) // 2, (p.height - bh) // 2
    p = p.crop((l, tp, l + bw, tp + bh))
    mask = Image.new("L", (bw, bh), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, bw, bh), radius=t.px(28), fill=255)
    shadow = Image.new("L", (t.w, t.h), 0)
    ImageDraw.Draw(shadow).rounded_rectangle((x0 + t.px(10), y0 + t.px(18), x1 + t.px(10), y1 + t.px(18)),
                                             radius=t.px(28), fill=140)
    shadow = shadow.filter(ImageFilter.GaussianBlur(t.px(24)))
    img.paste(Image.new("RGB", (t.w, t.h), (0, 0, 0)), (0, 0), shadow)
    img.paste(p, (x0, y0), mask)


# ── code editor ─────────────────────────────────────────────────────────────────

def _tokens(code: str, language: str):
    from pygments import lex
    from pygments.lexers import TextLexer, get_lexer_by_name
    try:
        lexer = get_lexer_by_name({"jsx": "jsx", "text": "text"}.get(language, language))
    except Exception:
        lexer = TextLexer()
    return list(lex(code, lexer))


def _token_color(ttype) -> tuple[int, int, int]:
    name = str(ttype).replace("Token.", "")
    while name:
        if name in TOKEN_COLORS:
            return TOKEN_COLORS[name]
        name = name.rsplit(".", 1)[0] if "." in name else ""
    return (220, 223, 228)


MIN_CODE_SIZE = 28          # never smaller: code must stay readable on a phone
MAX_CODE_SIZE = 34


def code_window_rows(t: "Theme", top: int, n: int) -> tuple[int, int]:
    """(font size, how many lines fit) for an n-line block below *top*."""
    bottom = t.h - t.px(170)                           # keep the subtitle area free
    avail = bottom - (top + t.px(106))
    size = MAX_CODE_SIZE
    while size > MIN_CODE_SIZE and int(t.px(size) * 1.45) * n > avail:
        size -= 2
    rows = max(4, avail // max(1, int(t.px(size) * 1.45)))
    return size, min(n, rows)


def _tokenised_lines(seg: dict) -> list[list[tuple[tuple[int, int, int], str]]]:
    """The code as coloured text per line."""
    per_line: list[list[tuple[tuple[int, int, int], str]]] = [[]]
    for ttype, val in _tokens(seg["code"], seg.get("code_language", "text")):
        parts = val.split("\n")
        for j, part in enumerate(parts):
            if j:
                per_line.append([])
            if part:
                per_line[-1].append((_token_color(ttype), part))
    return per_line


def _slice_tokens(toks: list[tuple[tuple[int, int, int], str]], a: int, b: int) -> list[tuple[tuple[int, int, int], str]]:
    """The tokens covering characters a..b of a tokenised line."""
    out, pos = [], 0
    for color, txt in toks:
        s, e = pos, pos + len(txt)
        pos = e
        if e <= a or s >= b:
            continue
        out.append((color, txt[max(0, a - s):min(len(txt), b - s)]))
    return out


def _wrap_rows(per_line: list, max_chars: int, indent: int = 4) -> list[tuple[int, int, int, int]]:
    """
    Split code lines that are wider than *max_chars* so they stay inside the editor window.
    Returns [(line index, first char, char after the last, indent)]: a long line continues on
    the next row, indented and without a line number, so line numbers never change.
    """
    rows = []
    for li, toks in enumerate(per_line):
        text = "".join(txt for _, txt in toks)
        length, start, first = len(text), 0, True
        while True:
            room = max(1, max_chars - (0 if first else indent))
            end = start + room
            if end >= length:
                rows.append((li, start, length, 0 if first else indent))
                break
            cut = text.rfind(" ", start + room // 2, end)        # break at a space when there is one
            cut = cut if cut > start else end
            rows.append((li, start, cut, 0 if first else indent))
            start = cut
            while start < length and text[start] == " ":
                start += 1
            first = False
            if start >= length:
                break
    return rows


def code_layout(t: "Theme", seg: dict, top: int) -> tuple[int, list[tuple[int, int, int, int]], int, int, int]:
    """
    How a code block is laid out below *top*: (font size, rows, line height, char width, rows that fit).
    The font only shrinks down to MIN_CODE_SIZE; after that the window scrolls.
    """
    per_line = _tokenised_lines(seg)
    bottom = t.h - t.px(170)
    avail = max(1, bottom - (top + t.px(106)))
    window_w = t.right - t.px(60) - t.px(60) - t.px(110) - t.px(48)   # minus gutter and padding
    size = MAX_CODE_SIZE
    while True:
        f = t.font(size, code=True)
        lh = int(f.size * 1.45)
        char_w = max(1.0, float(f.getlength("M")))
        layout = _wrap_rows(per_line, max(12, int(window_w // char_w)))
        fit = max(4, avail // lh)
        if len(layout) <= fit or size <= MIN_CODE_SIZE:
            return size, layout, lh, int(char_w), fit
        size -= 2


def _code_window(img: Image.Image, t: Theme, seg: dict, visible: int, top: int, row0: int | None = None) -> None:
    """Editor window. *visible* lines are shown (the rest appears line by line while it is spoken).
    Long code scrolls: a window of the rows that fit, ending at the newest visible row (or starting
    at *row0*), so the font never gets too small."""
    d = ImageDraw.Draw(img, "RGBA")
    lines = seg["code"].splitlines() or [""]
    n = len(lines)
    bottom = t.h - t.px(170)
    per_line = _tokenised_lines(seg)
    size, layout, lh, char_w, fit_rows = code_layout(t, seg, top)
    n_rows = len(layout)
    rows = min(n_rows, fit_rows)
    x0, x1 = t.px(60), t.right - t.px(60)
    y0 = top
    y1 = min(bottom, y0 + t.px(70) + lh * rows + t.px(36))
    visible_rows = sum(1 for r in layout if r[0] < min(visible, n))
    if row0 is None:
        row0 = max(0, min(visible_rows, n_rows) - rows)
    row0 = max(0, min(row0, n_rows - rows))
    d.rounded_rectangle((x0, y0, x1, y1), radius=t.px(22), fill=(*CODE_BG, 255), outline=(255, 255, 255, 25))
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        cx = x0 + t.px(34) + i * t.px(30)
        d.ellipse((cx - t.px(9), y0 + t.px(26), cx + t.px(9), y0 + t.px(44)), fill=c)
    if seg.get("code_filename"):
        ff = t.font(24, code=True)
        tx = x0 + t.px(140)
        tw = d.textlength(seg["code_filename"], font=ff)
        d.rounded_rectangle((tx, y0 + t.px(14), tx + tw + t.px(36), y0 + t.px(56)), radius=t.px(10),
                            fill=(255, 255, 255, 18))
        d.text((tx + t.px(18), y0 + t.px(35)), seg["code_filename"], font=ff, fill=MUTED, anchor="lm")
    f = t.font(size, code=True)
    gx = x0 + t.px(28)
    cx0 = x0 + t.px(110)
    y = y0 + t.px(76)
    focus = set(seg.get("highlight_lines") or [])
    if row0 > 0 or row0 + rows < n_rows:                 # scroll indicator
        bar_h = (y1 - y0 - t.px(90)) * rows / n_rows
        bar_y = y0 + t.px(76) + (y1 - y0 - t.px(90)) * row0 / n_rows
        d.rounded_rectangle((x1 - t.px(16), bar_y, x1 - t.px(8), bar_y + bar_h), radius=t.px(4), fill=(255, 255, 255, 70))
    for r in range(row0, min(visible_rows, row0 + rows)):
        li, a, b, indent = layout[r]
        if li + 1 in focus and visible >= n:
            d.rectangle((x0 + t.px(4), y - t.px(4), x1 - t.px(4), y + lh - t.px(8)), fill=(*t.accent, 40))
            d.rectangle((x0 + t.px(4), y - t.px(4), x0 + t.px(10), y + lh - t.px(8)), fill=(*t.accent, 255))
        if a == 0:
            d.text((gx, y), f"{li + 1:>2}", font=f, fill=CODE_GUTTER)
        x = cx0 + indent * char_w
        for color, txt in _slice_tokens(per_line[li], a, b):
            d.text((x, y), txt, font=f, fill=color)
            x += char_w * len(txt)
        y += lh
    if visible < n and visible_rows < row0 + rows:       # caret at the next line
        d.rectangle((cx0, y + t.px(4), cx0 + t.px(16), y + lh - t.px(12)), fill=(*t.accent, 220))


# ── slide types ─────────────────────────────────────────────────────────────────

LABELS = {
    "en": {"intro": "LESSON", "concept": "CONCEPT", "code": "CODE", "steps": "STEP BY STEP", "tip": "PRO TIP",
           "practice": "YOUR TURN", "quiz": "QUIZ", "recap": "RECAP", "outro": "NEXT"},
    "bn": {"intro": "লেসন", "concept": "ধারণা", "code": "কোড", "steps": "ধাপে ধাপে", "tip": "প্রো টিপ",
           "practice": "এবার আপনার পালা", "quiz": "কুইজ", "recap": "সংক্ষেপে", "outro": "পরবর্তী"},
}
WORDS = {
    "en": {"your_turn": "Your turn!", "pause": "Pause the video and try it", "answer": "Correct answer",
           "subscribe": "SUBSCRIBE", "thanks": "Thanks for watching!"},
    "bn": {"your_turn": "এবার আপনার পালা!", "pause": "ভিডিও pause করে নিজে চেষ্টা করুন", "answer": "সঠিক উত্তর",
           "subscribe": "SUBSCRIBE", "thanks": "দেখার জন্য ধন্যবাদ!"},
}


def render_segment(seg: dict, t: Theme, index: int, total: int, out_dir: Path, photo: Path | None,
                   durations: dict) -> list[tuple[Path, float]]:
    """
    Draw the frames of one segment. *durations* = {"speech": s, "pause": s, "lead": s}.
    Returns [(png, seconds)] covering lead + speech + pause exactly.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    kind = seg["kind"]
    lab = LABELS.get(t.lang, LABELS["en"]).get(kind, "")
    words = WORDS.get(t.lang, WORDS["en"])
    total_s = durations.get("lead", 0) + durations["speech"] + durations.get("pause", 0)
    frames: list[tuple[Path, float]] = []

    def save(img: Image.Image, name: str, sec: float) -> None:
        p = out_dir / f"{index:02d}_{name}.png"
        img.save(p, optimize=False)
        frames.append((p, max(0.05, sec)))

    def base() -> tuple[Image.Image, ImageDraw.ImageDraw]:
        img = _background(t)
        return img, _chrome(img, t, lab, index, total)

    if kind == "code":
        lines = max(1, len(seg["code"].splitlines()))
        reveal_time = durations["speech"] * 0.6
        steps = max(1, min(lines, int(reveal_time / 0.9)))
        per = reveal_time / steps
        for k in range(1, steps + 1):
            img, d = base()
            y = _heading(d, t, seg["heading"], t.px(128), 52)
            _code_window(img, t, seg, math.ceil(lines * k / steps), y + t.px(14))
            save(img, f"code{k:02d}", per)
        img, d = base()
        y = _heading(d, t, seg["heading"], t.px(128), 52)
        _, layout, _, _, fit_rows = code_layout(t, seg, y + t.px(14))
        focus = sorted(seg.get("highlight_lines") or [])
        hold = total_s - reveal_time
        if len(layout) <= fit_rows:
            _code_window(img, t, seg, lines, y + t.px(14))
            save(img, "code_full", hold)
        else:                                          # scroll to each focus area in turn
            first_row = {}
            for r, (li, _a, _b, _i) in enumerate(layout):
                first_row.setdefault(li, r)
            n_rows, win = len(layout), min(len(layout), fit_rows)
            starts = sorted({max(0, min(first_row.get(f - 1, 0) - win // 3, n_rows - win)) for f in focus} or [0])
            for j, st in enumerate(starts):
                img, d = base()
                y = _heading(d, t, seg["heading"], t.px(128), 52)
                _code_window(img, t, seg, lines, y + t.px(14), row0=st)
                save(img, f"code_focus{j}", hold / len(starts))
        return frames

    if kind == "quiz":
        opts = seg.get("quiz_options") or []
        for reveal in (False, True):
            img, d = base()
            y = _heading(d, t, seg.get("quiz_question") or seg["heading"], t.px(140), 54)
            f = t.font(38, "semibold")
            y += t.px(24)
            for i, o in enumerate(opts):
                good = reveal and i == seg.get("quiz_answer", 0)
                bad = reveal and not good
                fill = (*GREEN, 60) if good else ((255, 255, 255, 10) if bad else (255, 255, 255, 18))
                outline = (*GREEN, 255) if good else (255, 255, 255, 40)
                h = t.px(96)
                d.rounded_rectangle((t.px(60), y, t.right - t.px(60), y + h), radius=t.px(20), fill=fill,
                                    outline=outline, width=t.px(3))
                d.ellipse((t.px(84), y + t.px(20), t.px(140), y + t.px(76)),
                          fill=(*GREEN, 255) if good else (*t.accent, 255))
                d.text((t.px(112), y + h // 2), "ABCD"[i], font=t.font(30, "bold"), fill=(15, 15, 20), anchor="mm")
                d.text((t.px(170), y + h // 2), o, font=f, fill=TEXT if not bad else MUTED, anchor="lm")
                y += h + t.px(20)
            if reveal:
                d.text((t.right - t.px(60), t.px(150)), words["answer"], font=t.font(34, "bold"),
                       fill=GREEN, anchor="ra")
            save(img, "quiz_answer" if reveal else "quiz_q",
                 (durations.get("lead", 0) + durations.get("pause", 0)) if not reveal else durations["speech"])
        return frames

    if kind == "practice":
        pause = durations.get("pause", 0)
        # the countdown ring sits at the right of the content area, the task text to its left
        ring_r, ring_cx, ring_cy = t.px(120), t.right - t.px(215), t.h // 2 + t.px(60)
        img, d = base()
        y = _heading(d, t, seg["heading"] or words["your_turn"], t.px(150), 72)
        _bullets(d, t, seg.get("bullets") or [], t.px(60), y + t.px(30), t.right - t.px(160), 40, numbered=True)
        save(img, "practice", durations["speech"] + durations.get("lead", 0))
        secs = max(1, int(round(pause)))
        for k in range(secs, 0, -1):
            img, d = base()
            y = _heading(d, t, seg["heading"] or words["your_turn"], t.px(150), 72)
            _bullets(d, t, seg.get("bullets") or [], t.px(60), y + t.px(30), ring_cx - ring_r - t.px(40), 40,
                     numbered=True)
            d.ellipse((ring_cx - ring_r, ring_cy - ring_r, ring_cx + ring_r, ring_cy + ring_r),
                      outline=(255, 255, 255, 40), width=t.px(16))
            d.arc((ring_cx - ring_r, ring_cy - ring_r, ring_cx + ring_r, ring_cy + ring_r), -90,
                  -90 + 360 * k / secs, fill=(*t.accent, 255), width=t.px(16))
            d.text((ring_cx, ring_cy), str(k), font=t.font(120, "bold"), fill=TEXT, anchor="mm")
            d.text((ring_cx, ring_cy + ring_r + t.px(50)), words["pause"], font=t.font(30), fill=MUTED, anchor="mm")
            save(img, f"count{k}", pause / secs)
        return frames

    img, d = base()
    has_photo = bool(photo) and kind in ("intro", "concept", "tip")
    text_w = (t.w * 0.52) if has_photo else (t.right - t.px(160))
    if kind == "intro":
        y = _heading(d, t, seg["heading"], t.px(200), 84, text_w)
        sub = seg.get("bullets") or []
        y = _bullets(d, t, sub, t.px(60), y + t.px(30), text_w, 40)
    elif kind == "outro":
        y = _heading(d, t, words["thanks"], t.px(220), 84)
        y = _bullets(d, t, [seg["heading"]] + (seg.get("bullets") or []), t.px(60), y + t.px(30), t.right - t.px(200), 40)
        bw, bh = t.px(420), t.px(110)
        bx, by = t.px(60), y + t.px(40)
        d.rounded_rectangle((bx, by, bx + bw, by + bh), radius=t.px(24), fill=(220, 38, 38, 255))
        d.text((bx + bw // 2, by + bh // 2), words["subscribe"], font=t.font(46, "bold"), fill=(255, 255, 255),
               anchor="mm")
    else:
        y = _heading(d, t, seg["heading"], t.px(150), 64, text_w)
        if kind == "tip":
            d.rounded_rectangle((t.px(60), y + t.px(10), t.px(72), y + t.px(10) + t.px(46) * max(1, len(seg.get("bullets") or [1])) * 2),
                                radius=t.px(6), fill=(*t.accent, 255))
        _bullets(d, t, seg.get("bullets") or [], t.px(60) + (t.px(30) if kind == "tip" else 0), y + t.px(30),
                 text_w, 40, numbered=(kind == "steps"), check=(kind == "recap"))
    if has_photo:
        _photo_card(img, t, photo, (int(t.w * 0.60), t.px(150), t.w - t.px(60), t.h - t.px(120)))
    save(img, kind, total_s)
    return frames


def render_thumbnail(lesson: dict, t: Theme, photo: Path | None, dest: Path) -> Path:
    """1280x720 thumbnail: big bold title (accent + white), badge, code card or real photo."""
    from thumb import save_thumbnail_jpeg
    T = Theme(1280, 720, t.lang, "#%02x%02x%02x" % t.accent, t.brand)
    img = _background(T)
    d = ImageDraw.Draw(img, "RGBA")
    if photo and Path(photo).exists():
        _photo_card(img, T, photo, (int(T.w * 0.56), T.px(150), T.w - T.px(50), T.h - T.px(100)))
    else:
        code = next((s for s in lesson["segments"] if s["kind"] == "code"), None)
        if code:
            mini = dict(code, code="\n".join(code["code"].splitlines()[:8]))
            sub = Image.new("RGB", (1920, 1080), BG_TOP)
            _code_window(sub, Theme(1920, 1080, t.lang, "#%02x%02x%02x" % t.accent, ""), mini, 99, 80)
            sub = sub.crop((40, 60, 1880, 760)).resize((int(T.w * 0.44), int(T.w * 0.44 * 700 / 1840)))
            img.paste(sub, (int(T.w * 0.54), T.px(200)))
    badge = (lesson.get("thumbnail_badge") or "").upper()
    if badge:
        f = T.font(40, "bold")
        bw = d.textlength(badge, font=f)
        d.rounded_rectangle((T.px(50), T.px(60), T.px(50) + bw + T.px(48), T.px(60) + T.px(70)), radius=T.px(16),
                            fill=(*T.accent, 255))
        d.text((T.px(74), T.px(95)), badge, font=f, fill=(15, 15, 20), anchor="lm")
    words = (lesson.get("thumbnail_text") or lesson.get("title") or "").upper().split()
    max_w = T.w * 0.5
    size = 150
    while size > 70:
        f = T.font(size, "bold")
        lines = _wrap(d, " ".join(words), f, max_w, 3)
        if len(lines) <= 3 and all(d.textlength(ln, font=f) <= max_w for ln in lines):
            break
        size -= 8
    y = T.px(170)
    for i, ln in enumerate(lines):
        col = (*T.accent, 255) if i == len(lines) - 1 and len(lines) > 1 else (255, 255, 255, 255)
        d.text((T.px(50) + T.px(4), y + T.px(5)), ln, font=f, fill=(0, 0, 0, 160))
        d.text((T.px(50), y), ln, font=f, fill=col)
        y += int(f.size * 1.04)
    if lesson.get("thumbnail_sub"):
        d.text((T.px(54), y + T.px(18)), lesson["thumbnail_sub"], font=T.font(40, "semibold"), fill=(230, 233, 240))
    dest.parent.mkdir(parents=True, exist_ok=True)
    save_thumbnail_jpeg(img, dest)
    return dest
