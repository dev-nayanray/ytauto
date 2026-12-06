"""
Thumbnails for meditation, rain ambience, 4K scenic and Quran videos, built for click-through.

How a thumbnail is made:
  1. Hero picture: the best frame of the video's best clips. Next to every clip still the footage
     stage can store the frame that was approved for the clip ("<still>.hero.jpg"); both take part.
     Frames are ranked by the clip's beauty score, mood-fitting exposure, colour and contrast
     (billboards, clutter and harsh daytime shots lose).
  2. Cinematic grade: exposure lifted to feed brightness with a gamma curve, gentle S-curve,
     richer colour, cool shadows / warm highlights, a soft glow, vignette and sharpening.
  3. Typography: a short title in heavy type with a dark outline, a soft shadow and a vertical
     sheen; the key word in the style's accent colour; a benefit line; a duration / quality badge.
     Where the style allows it, the text goes to the calmer, darker side of the picture so the
     hero stays unobstructed.

Styles (matching top competitor channels):
  cozy_ambience – Ambient Renders / Nomadic Ambience: badge in a top corner, title on the calm side
  scenic_4k     – Scenic Relaxation / 4K Relaxation: same, brighter and richer
  deep_sleep    – Soothing Relaxation / Meditative Mind: centered lower third, gold accents
  quran         – dignified serif type, thin gold frame
  classic       – big white title in the centre

Kept under YouTube's 2 MB limit via thumb.save_thumbnail_jpeg.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat

W, H = 1280, 720

# Heavy display type for titles: the first file that exists on this computer is used.
_DISPLAY = [
    r"C:\Windows\Fonts\seguibl.ttf", r"C:\Windows\Fonts\ariblk.ttf",
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf", r"C:\Windows\Fonts\arialbd.ttf",
]
_BOLD = [
    r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\bahnschrift.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
_SEMI = [
    r"C:\Windows\Fonts\seguisb.ttf", r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
_SERIF = [
    r"C:\Windows\Fonts\georgiab.ttf", r"C:\Windows\Fonts\timesbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    *_BOLD,
]
_ACCENT = {
    "cozy_ambience": (255, 192, 84), "scenic_4k": (255, 206, 104), "deep_sleep": (255, 206, 116),
    "quran": (232, 194, 110), "classic": (255, 255, 255),
}
_GENERIC = {"MUSIC", "SOUND", "SOUNDS", "SOUNDSCAPE", "AMBIENCE", "AMBIENT", "4K", "HDR", "VIDEO", "HD", "FILM"}
# How bright the hero picture should be in the feed, by mood (mean brightness, 0..255).
_FEED_BRIGHTNESS = {"night": 96.0, "warm_indoor": 112.0, "dusk": 116.0, "mystical": 104.0}
_MARGIN = 150          # text never sits closer to the edge than this (leaves room for the accent bar)


def _font(candidates: list[str], size: int):
    for c in candidates:
        if Path(c).exists():
            try:
                return ImageFont.truetype(c, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


# ── choosing the hero picture ───────────────────────────────────────────────────

def score_cover(img: Image.Image, mood: str = "day") -> float:
    """
    Score a candidate frame for thumbnail suitability.
    Unlike naive edge-counting (which prefers billboards and busy twigs), this balances
    mood-appropriate exposure, rich colour saturation, and healthy contrast without
    rewarding harsh high-frequency text clutter.
    """
    small = img.convert("RGB").resize((160, 90))
    gray = small.convert("L")
    hsv = small.convert("HSV")
    st_g = ImageStat.Stat(gray)
    sat = ImageStat.Stat(hsv).mean[1]
    mean = st_g.mean[0]
    std = st_g.stddev[0]
    edges = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0]

    target = {
        "night": 62.0,
        "warm_indoor": 78.0,
        "dusk": 92.0,
        "mystical": 80.0,
    }.get(mood, 112.0)

    exposure = -abs(mean - target) * 0.7
    # Penalize extreme daytime brightness on night themes, and pitch-black frames on all themes.
    if mean < 18:
        exposure -= 40.0
    if mood == "night" and mean > 135:
        exposure -= (mean - 135) * 1.4
    # Moderate detail is great; excessive sharp edges (>32) usually mean text/signs/messy branches.
    detail = min(edges, 28.0) * 1.1 - max(0.0, edges - 32.0) * 1.8
    return exposure + min(std, 65.0) * 0.65 + min(sat, 150.0) * 0.28 + detail


def hero_candidates(images: list[Path]) -> list[Path]:
    """*images* plus the approved source frames the footage stage stored next to them
    ("<still>.hero.jpg")."""
    out: list[Path] = []
    for p in images:
        p = Path(p)
        out.append(p)
        hero = p.with_name(f"{p.stem}.hero{p.suffix}")
        if hero.exists():
            out.append(hero)
    return out


def pick_cover(images: list[Path], mood: str = "day", scores: dict[str, float] | None = None) -> Path:
    """Pick the best hero frame, prioritising the clip's beauty (Vision QA) score when present."""
    scores = scores or {}

    def _rank(p: Path) -> tuple[float, int]:
        base = score_cover(Image.open(p), mood=mood)
        hero = int(p.stem.endswith(".hero"))
        vscore = scores.get(p.name)
        if vscore is None and hero:
            vscore = scores.get(p.with_name(p.name.replace(".hero", "")).name)
        if vscore is not None:
            # Vision score (0..10) carries primary weight so verified hero shots always win.
            return float(vscore) * 25.0 + base * 0.35, hero
        return base, hero

    return max(hero_candidates(images), key=_rank)


def _cover_crop(img: Image.Image) -> Image.Image:
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale + 0.5), int(img.height * scale + 0.5)), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


# ── cinematic grade ─────────────────────────────────────────────────────────────

def cinematic(img: Image.Image, mood: str = "day", style: str = "classic") -> Image.Image:
    """Make the hero feed-ready: brighter, richer and deeper than the calm picture in the video."""
    arr = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    weights = np.array([0.299, 0.587, 0.114], dtype=np.float32)
    mean = float((arr @ weights).mean()) * 255.0
    target = _FEED_BRIGHTNESS.get(mood, 120.0) + (8.0 if style == "scenic_4k" else 0.0)
    # Gamma opens the shadows and keeps the highlights (or gently tames a bright frame).
    gamma = math.log(min(target, 150.0) / 255.0) / math.log(max(mean, 8.0) / 255.0)
    arr = np.power(arr, float(np.clip(gamma, 0.55, 1.7)))
    # Gentle S-curve: deeper shadows, brighter highlights, nothing crushed.
    arr = np.clip(arr + 0.16 * (arr - 0.5) * (1.0 - np.abs(arr - 0.5) * 1.4), 0.0, 1.0)
    # Cool shadows and warm highlights, very subtle, for a filmic look.
    lum = arr @ weights
    arr[..., 2] += 0.09 * (1.0 - lum) ** 2
    arr[..., 0] += 0.065 * lum ** 2
    arr[..., 1] += 0.03 * lum ** 2
    arr = np.clip(arr, 0.0, 1.0)
    # Glow: the brightest areas bloom softly.
    hot = np.clip((arr.max(axis=2) - 0.62) / 0.38, 0.0, 1.0)
    if hot.max() > 0:
        bloom = np.asarray(
            Image.fromarray((hot * 255.0).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(22)),
            dtype=np.float32) / 255.0
        arr = 1.0 - (1.0 - arr) * (1.0 - bloom * 0.22)[..., None]
    # Vignette: attention to the middle.
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    r2 = ((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2
    arr = arr * (1.0 - 0.16 * np.clip(r2 - 0.35, 0.0, None) / 1.65)[..., None]
    out = Image.fromarray((np.clip(arr, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8))
    out = ImageEnhance.Color(out).enhance(1.14 if style == "quran" else 1.24)
    return out.filter(ImageFilter.UnsharpMask(radius=2, percent=70, threshold=3))


def grade(img: Image.Image, style: str = "classic") -> Image.Image:
    """Cinematic polish (kept for callers of the older name)."""
    return cinematic(img, mood="day", style=style)


# ── typography ──────────────────────────────────────────────────────────────────

def _fit(draw: ImageDraw.ImageDraw, text: str, fonts: list[str], start: int, max_w: float, min_size: int):
    size = start
    while size > min_size:
        f = _font(fonts, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return _font(fonts, min_size)


def title_lines(label: str) -> list[list[str]]:
    """
    The title as one or two lines of at most three words in total. Generic fillers (MUSIC, SOUNDS,
    AMBIENCE…) are the first to go when the text is too long for a thumbnail.
    """
    text = re.sub(r"[|•·:;,\"'()\[\]{}«»…]", " ", str(label or "").upper())
    words = [w for w in text.split() if w]
    kept = [w for w in words if w.strip(".!") not in _GENERIC]
    if len(kept) >= 2:                                        # never drop down to a single word
        words = kept
    if len(words) > 3:                                        # too many: keep the opening words and the last
        words = words[:2] + words[-1:]
    words = words[:3] or ["RELAX", "SLEEP"]
    if len(words) == 1 or (len(words) == 3 and words[1] == "&"):
        return [words]
    if len(words) == 2:
        return [words] if sum(map(len, words)) <= 11 else [[words[0]], [words[1]]]
    # three words: split where the two lines end up most even
    return [[words[0]], words[1:]] if len(words[0]) <= len(words[1]) + len(words[2]) else [words[:2], [words[2]]]


def _soften(img: Image.Image, height_share: float, max_alpha: int, side: str = "both",
            tint: tuple[int, int, int] = (4, 6, 12)) -> Image.Image:
    """Darken the bottom of the picture with a smooth gradient so type stays readable.
    *side* "left" or "right" keeps the other half of the picture almost untouched."""
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    y0 = int(H * (1.0 - height_share))
    span = max(1, H - y0)
    columns = [(0, W, 1.0)] if side == "both" else [(x, x + 8, 1.0 - x / W if side == "left" else x / W)
                                                     for x in range(0, W, 8)]
    for y in range(y0, H):
        alpha = int(max_alpha * ((y - y0) / span) ** 1.45)
        for x, x2, share in columns:
            od.line([(x, y), (x2, y)], fill=(*tint, alpha if side == "both" else int(alpha * (0.35 + 0.65 * share))))
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def _top_gradient(img: Image.Image, height_share: float = 0.20, max_alpha: int = 110,
                  tint: tuple[int, int, int] = (4, 6, 12)) -> Image.Image:
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    y1 = int(H * height_share)
    for y in range(0, y1):
        t = (1.0 - y / max(1, y1)) ** 1.5
        od.line([(0, y), (W, y)], fill=(*tint, int(max_alpha * t)))
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def _draw_pill(img: Image.Image, text: str, x: int, y: int, align: str = "left",
               bg: tuple[int, int, int, int] = (10, 12, 20, 205),
               border: tuple[int, int, int, int] = (255, 255, 255, 170),
               fg: tuple[int, int, int, int] = (255, 255, 255, 250),
               font_size: int = 30, accent: tuple[int, int, int] | None = None) -> Image.Image:
    """A rounded label with a small accent dot in front of the text."""
    if not text:
        return img
    rgba = img.convert("RGBA")
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f = _font(_BOLD, font_size)
    tw = int(d.textlength(text, font=f))
    pad_x, pad_y = 24, 13
    dot = 14 if accent else 0
    bw, bh = tw + pad_x * 2 + (dot + 14 if dot else 0), font_size + pad_y * 2
    bx = x if align == "left" else (x - bw if align == "right" else x - bw // 2)
    d.rounded_rectangle([bx, y, bx + bw, y + bh], radius=bh // 2, fill=bg, outline=border, width=2)
    tx = bx + pad_x
    if dot:
        cy = y + bh // 2
        d.ellipse([tx, cy - dot // 2, tx + dot, cy + dot // 2], fill=(*accent, 255))
        tx += dot + 14
    d.text((tx, y + pad_y - 3), text, font=f, fill=fg)
    return Image.alpha_composite(rgba, ov).convert("RGB")


def _sheen(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    """A vertical two-colour gradient the size of the canvas (drawn through a text mask)."""
    ramp = np.linspace(0.0, 1.0, size[1], dtype=np.float32)[:, None, None]
    a, b = np.array(top, dtype=np.float32), np.array(bottom, dtype=np.float32)
    rows = a + (b - a) * ramp                                   # one row per line of the canvas
    return Image.fromarray(np.broadcast_to(rows, (size[1], size[0], 3)).astype(np.uint8)).convert("RGBA")


def _title_font(draw: ImageDraw.ImageDraw, lines: list[list[str]], fonts: list[str], max_w: float, start: int):
    """(font, line height, width of every line) with the largest size that fits *max_w*."""
    size = start
    while size > 60:
        f = _font(fonts, size)
        if max(draw.textlength(" ".join(ln), font=f) for ln in lines) <= max_w:
            break
        size -= 4
    f = _font(fonts, size)
    return f, int(size * 1.14), [draw.textlength(" ".join(ln), font=f) for ln in lines]


def _draw_title(img: Image.Image, lines: list[list[str]], font, line_h: int, widths: list[float], align: str,
                y_top: int, accent: tuple[int, int, int], accent_last: bool = True) -> Image.Image:
    """
    Heavy title: dark outline, soft shadow, vertical sheen, the key word in the accent colour.
    *align* is "left", "right" or "center" inside the margin.
    """
    draw = ImageDraw.Draw(img)
    block_w = int(max(widths)) + 6
    x_left = _MARGIN if align == "left" else (W - _MARGIN - block_w if align == "right" else (W - block_w) // 2)
    space = draw.textlength(" ", font=font)
    placed: list[tuple[str, float, int]] = []
    for n, ln in enumerate(lines):
        x = x_left + (block_w - 6 - widths[n]) / 2
        for word in ln:
            placed.append((word, x, y_top + n * line_h))
            x += draw.textlength(word, font=font) + space
    accent_index = len(placed) - 1 if (accent_last and placed) else -1
    stroke = max(3, getattr(font, "size", 100) // 24)
    shadow = Image.new("L", img.size, 0)
    sd = ImageDraw.Draw(shadow)
    outline = Image.new("RGBA", img.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(outline)
    for word, x, y in placed:
        sd.text((x + 4, y + 9), word, font=font, fill=210)
        od.text((x, y), word, font=font, fill=(8, 6, 12, 225), stroke_width=stroke + 2, stroke_fill=(8, 6, 12, 225))
    shadow = shadow.filter(ImageFilter.GaussianBlur(13))
    out = img.convert("RGBA")
    out = Image.composite(Image.new("RGB", img.size, (0, 0, 0)), out, shadow.point(lambda v: int(v * 0.62)))
    out = Image.alpha_composite(out.convert("RGBA"), outline)
    light = tuple(min(255, int(c + (255 - c) * 0.45)) for c in accent)
    sheen_white = _sheen(img.size, (255, 255, 255), (214, 221, 234))
    sheen_accent = _sheen(img.size, light, accent)
    for k, (word, x, y) in enumerate(placed):
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).text((x, y), word, font=font, fill=255)
        out.paste(sheen_accent if k == accent_index else sheen_white, (0, 0), mask)
    return out.convert("RGB")


def _draw_sub(img: Image.Image, text: str, y: int, align: str, max_w: float,
              colour: tuple[int, int, int] = (255, 240, 214)) -> Image.Image:
    """The benefit line: warm white, thin dark outline, soft shadow."""
    draw = ImageDraw.Draw(img)
    f = _fit(draw, text, _SEMI, 50, max_w, 28)
    tw = draw.textlength(text, font=f)
    x = (W - tw) / 2 if align == "center" else (_MARGIN + 34 if align == "left" else W - _MARGIN - 34 - tw)
    shadow = Image.new("L", img.size, 0)
    ImageDraw.Draw(shadow).text((x + 2, y + 5), text, font=f, fill=200)
    shadow = shadow.filter(ImageFilter.GaussianBlur(8))
    out = Image.composite(Image.new("RGB", img.size, (0, 0, 0)), img.convert("RGB"),
                          shadow.point(lambda v: int(v * 0.6))).convert("RGBA")
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((x, y), text, font=f, fill=(*colour, 255), stroke_width=2, stroke_fill=(8, 6, 12, 210))
    return Image.alpha_composite(out, layer).convert("RGB")


def _calmer_side(img: Image.Image) -> str:
    """'left' or 'right': the lower side of the picture with less detail and less light."""
    edges = img.convert("L").resize((320, 180)).filter(ImageFilter.FIND_EDGES)
    lum = img.convert("L").resize((320, 180))

    def cost(box) -> float:
        return ImageStat.Stat(edges.crop(box)).mean[0] + ImageStat.Stat(lum.crop(box)).mean[0] * 0.6

    return "left" if cost((0, 84, 150, 180)) <= cost((170, 84, 320, 180)) else "right"


def design(img: Image.Image, label: str, sub: str, badge: str, style: str, serif: bool = False,
           align: str = "auto", middle: bool = False, frame: bool = False) -> Image.Image:
    """Badge, title and benefit line over the graded hero picture.
    *align* "auto" puts the text on the calmer side of the picture, "center" centres it;
    *middle* centres the whole block vertically (classic)."""
    accent = _ACCENT.get(style, (255, 255, 255))
    side = _calmer_side(img) if align == "auto" else "center"
    text_align = "center" if side == "center" else side
    max_w = W - 2 * (_MARGIN + 8) if side != "center" else int(W * 0.88)
    img = _top_gradient(img)
    img = _soften(img, 0.60, 195 if middle else 210, side=side)
    if frame:
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(ov).rounded_rectangle([24, 24, W - 24, H - 24], radius=16, outline=(*accent, 160), width=2)
        img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
    if badge:
        img = _draw_pill(img, badge.upper(), {"left": W - 44, "right": 44}.get(side, W // 2), 38,
                         align={"left": "right", "right": "left"}.get(side, "center"),
                         border=(*accent, 200), accent=accent)
    lines = title_lines(label)
    font, line_h, widths = _title_font(ImageDraw.Draw(img), lines, _SERIF if serif else _DISPLAY, max_w,
                                       100 if serif else 124)
    block_h = line_h * len(lines) + int(getattr(font, "size", 100) * 0.14)
    sub_clean = " ".join(str(sub or "").split())
    sub_h = 68 if sub_clean else 0
    y = int(H * 0.5 - (block_h + sub_h) / 2) if middle else H - 44 - sub_h - block_h
    img = _draw_title(img, lines, font, line_h, widths, text_align, y, accent, accent_last=style != "classic")
    if side != "center":
        bar_x = _MARGIN - 40 if side == "left" else W - _MARGIN + 30
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(ov).rounded_rectangle([bar_x, y + 10, bar_x + 10, y + block_h - 14], radius=5, fill=(*accent, 255))
        img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
    if sub_clean:
        img = _draw_sub(img, sub_clean, y + block_h + 2, text_align, max_w)
    return img


def make_thumbnail(images: list[Path], label: str, sub: str, dest: Path,
                   style: str = "classic", mood: str = "day",
                   scores: dict[str, float] | None = None,
                   badge: str = "", cover: Path | None = None) -> Path:
    """
    Generate a 1280x720 YouTube thumbnail under 2 MB.
    *style*: classic | cozy_ambience | scenic_4k | deep_sleep | quran
    *mood*: expected theme mood used by pick_cover when selecting from *images*
    *scores*: optional Vision QA scores keyed by image filename
    *badge*: optional pill text (e.g. '8 HOURS • 4K' or '432 Hz • 8 HRS')
    *cover*: use this hero picture instead of choosing one from *images*
    """
    from thumb import save_thumbnail_jpeg
    images = [Path(p) for p in (images or []) if Path(p).exists()]
    if cover is None and images:
        cover = pick_cover(images, mood=mood, scores=scores)
    if cover is not None and Path(cover).exists():
        img = _cover_crop(Image.open(cover).convert("RGB"))
    else:
        img = Image.new("RGB", (W, H), (30, 38, 66))
    img = cinematic(img, mood=mood, style=style)
    sub_clean = " ".join(str(sub or "").split())

    if style in ("cozy_ambience", "scenic_4k"):
        img = design(img, label, sub_clean, badge, style)
    elif style == "deep_sleep":
        img = design(img, label, sub_clean, badge, style, align="center")
    elif style == "quran":
        img = design(img, label, sub_clean, badge, style, serif=True, align="center", frame=True)
    else:
        img = design(img, label, sub_clean, "", style, align="center", middle=True)

    dest.parent.mkdir(parents=True, exist_ok=True)
    save_thumbnail_jpeg(img, dest)
    return dest


# ── variants + choosing the strongest ───────────────────────────────────────────

# For each house style, a second layout to test against it.
_ALT_STYLE = {"cozy_ambience": "deep_sleep", "scenic_4k": "deep_sleep", "deep_sleep": "scenic_4k",
              "classic": "deep_sleep", "quran": "quran"}


def distinct_heroes(images: list[Path], mood: str = "day", scores: dict[str, float] | None = None,
                    n: int = 3) -> list[Path]:
    """The *n* best hero pictures that do not look alike (best first)."""
    from meditation.footage import looks_like, preview_hash
    scores = scores or {}

    def rank(p: Path) -> float:
        try:
            base = score_cover(Image.open(p), mood=mood)
        except Exception:
            return -1e9
        vs = scores.get(p.name)
        if vs is None and p.stem.endswith(".hero"):
            vs = scores.get(p.with_name(p.name.replace(".hero", "")).name)
        return float(vs) * 25.0 + base * 0.35 if vs is not None else base

    out, hashes = [], []
    for p in sorted(hero_candidates([Path(x) for x in images if Path(x).exists()]), key=rank, reverse=True):
        try:
            h = preview_hash(Path(p).read_bytes())
        except OSError:
            continue
        if looks_like(h, hashes):
            continue
        out.append(p)
        hashes.append(h)
        if len(out) >= n:
            break
    return out


def make_variants(images: list[Path], label: str, sub: str, out_dir: Path, style: str = "classic",
                  mood: str = "day", scores: dict[str, float] | None = None, badge: str = "") -> list[dict]:
    """
    Three thumbnail designs (thumbnail_v1..3.jpg in *out_dir*): the best hero in the house style, the
    second-best (different-looking) hero in the house style, and the best hero in a second layout.
    Returns [{"path", "style", "cover"}].
    """
    heroes = distinct_heroes(images, mood=mood, scores=scores, n=2)
    plans = []
    if heroes:
        plans.append((heroes[0], style))
        if len(heroes) > 1:
            plans.append((heroes[1], style))
        alt = _ALT_STYLE.get(style, "deep_sleep")
        if alt != style:
            plans.append((heroes[0], alt))
    else:
        plans.append((None, style))
    out = []
    for k, (cover, st) in enumerate(plans, start=1):
        dest = Path(out_dir) / f"thumbnail_v{k}.jpg"
        make_thumbnail(images, label, sub, dest, style=st, mood=mood, scores=scores, badge=badge, cover=cover)
        out.append({"path": dest, "style": st, "cover": Path(cover).name if cover else None})
    return out


def _small_jpeg_b64(raw_or_path, width: int = 640) -> str:
    import base64
    import io
    im = Image.open(io.BytesIO(raw_or_path) if isinstance(raw_or_path, (bytes, bytearray))
                    else raw_or_path).convert("RGB")
    if im.width > width:
        im = im.resize((width, max(1, int(im.height * width / im.width))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def choose_variant(variants: list[dict], title: str, mood: str, s=None, references: list[bytes] | None = None,
                   slug: str = "") -> tuple[int, str]:
    """
    Claude Vision compares the designs (and, when given, the current top thumbnails of the niche) and
    returns (index of the strongest design, reason). Without Claude: (0, ...) - the best hero in the
    house style.
    """
    if len(variants) < 2:
        return 0, "only one design"
    try:
        from meditation.director import claude_status
        ok, why = claude_status(s)
    except Exception:
        ok, why = False, "unavailable"
    if not ok:
        return 0, f"house style (Claude not used: {why})"
    try:
        import json

        import anthropic
        from config import ANTHROPIC_API_KEY
        content: list = []
        for ref in (references or [])[:4]:
            try:
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                            "data": _small_jpeg_b64(ref, 480)}})
            except Exception:
                continue
        n_refs = len(content)
        for v in variants:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                        "data": _small_jpeg_b64(v["path"])}})
        schema = {"type": "object", "properties": {
            "best": {"type": "integer"}, "scores": {"type": "array", "items": {"type": "number"}},
            "reason": {"type": "string"}}, "required": ["best", "scores", "reason"], "additionalProperties": False}
        refs_txt = (f"The first {n_refs} images are thumbnails of the most-viewed videos in this niche right now: "
                    "use them as the bar for what earns clicks. " if n_refs else "")
        content.append({"type": "text", "text": (
            f"{refs_txt}The last {len(variants)} images are candidate thumbnails (numbered 1-{len(variants)}) for a "
            f"calm YouTube video titled '{title}' (mood: {mood}). Judge as a YouTube thumbnail expert: which one "
            "gets the most clicks from people looking for sleep/relaxation videos while staying calm and premium? "
            "Weigh: instant readability at small size, a striking but calm hero picture, clean composition, "
            "text not covering the subject, colours that stand out in the feed, and a match to the title. "
            "best = the number (1-based) of the strongest candidate; scores = 0-10 for each candidate in order.")})
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        model = getattr(s, "claude_model", "") or "claude-opus-5-5"
        resp = client.beta.messages.create(
            model=model, max_tokens=600, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": content}])
        try:
            from cost_tracker import log_usage
            log_usage("meditation_thumbnail", resp.model, resp.usage.input_tokens, resp.usage.output_tokens, slug=slug)
        except Exception:
            pass
        texts = [b.text for b in resp.content if b.type == "text" and b.text.strip()]
        ans = json.loads(texts[-1]) if texts else {}
        best = int(ans.get("best") or 1) - 1
        if not 0 <= best < len(variants):
            return 0, "house style (unreadable answer)"
        return best, str(ans.get("reason") or "")[:300]
    except Exception as exc:
        return 0, f"house style (vision pick failed: {type(exc).__name__})"
