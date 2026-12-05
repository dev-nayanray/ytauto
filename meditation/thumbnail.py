"""
Competitor-grade thumbnails for meditation, rain ambience, 4K scenic, and Quran videos.

Key upgrades over the legacy single-template cover:
  - Vision-score & mood-aware frame picker (no longer rewards bright daytime clutter
    or high-edge-count text billboards over moody night/fireplace scenes)
  - 5 distinct layout styles matching top competitor channels:
      * cozy_ambience – Ambient Renders / Nomadic Ambience: unobstructed focal scene,
                        sleek top-left glass badge (e.g. "8 HOURS • DARK SCREEN"),
                        subtle bottom-left title over a smooth shadow gradient
      * scenic_4k     – Scenic Relaxation / 4K Relaxation: rich cinematic contrast,
                        crisp top-right "4K HDR" + duration pill, clean lower-third
                        tracked uppercase title
      * deep_sleep    – Soothing Relaxation / Meditative Mind / SleepTube: moody
                        twilight grading, refined upper/lower typography leaving the
                        horizon clear, subtle frequency/duration accent pill
      * quran         – Omar Hisham Al Arabi / Islam Sobhi: midnight indigo-gold
                        cinematic tone, thin gold frame accent, dignified typography
      * classic       – Legacy centered bold white title (backwards-compatible default)
  - Kept under YouTube's 2 MB limit via thumb.save_thumbnail_jpeg.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat

W, H = 1280, 720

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
]
_SERIF = [
    r"C:\Windows\Fonts\georgiab.ttf", r"C:\Windows\Fonts\timesbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    *_BOLD,
]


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


def pick_cover(images: list[Path], mood: str = "day", scores: dict[str, float] | None = None) -> Path:
    """Pick the best hero frame, prioritizing Vision QA scores when present."""
    scores = scores or {}

    def _rank(p: Path) -> float:
        base = score_cover(Image.open(p), mood=mood)
        vscore = scores.get(p.name)
        if vscore is not None:
            # Vision score (0..10) carries primary weight so verified hero shots always win.
            return float(vscore) * 25.0 + base * 0.35
        return base

    return max(images, key=_rank)


def _cover_crop(img: Image.Image) -> Image.Image:
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale + 0.5), int(img.height * scale + 0.5)), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def grade(img: Image.Image, style: str = "classic") -> Image.Image:
    """Style-matched cinematic polish."""
    mean = ImageStat.Stat(img.convert("L")).mean[0]
    if style in ("cozy_ambience", "deep_sleep", "quran"):
        if mean < 50:
            img = ImageEnhance.Brightness(img).enhance(min(1.35, 68 / max(mean, 24)))
        elif mean > 135:
            # Soften overly bright frames so moody thumbnails stay atmospheric.
            img = ImageEnhance.Brightness(img).enhance(0.82)
        img = ImageEnhance.Contrast(img).enhance(1.14)
        img = ImageEnhance.Color(img).enhance(1.16)
    elif style == "scenic_4k":
        if mean < 75:
            img = ImageEnhance.Brightness(img).enhance(min(1.35, 95 / max(mean, 30)))
        img = ImageEnhance.Contrast(img).enhance(1.12)
        img = ImageEnhance.Color(img).enhance(1.22)
    else:
        if mean < 85:
            img = ImageEnhance.Brightness(img).enhance(min(1.45, 100 / max(mean, 30)))
        img = ImageEnhance.Contrast(img).enhance(1.08)
        img = ImageEnhance.Color(img).enhance(1.12)
    return img.filter(ImageFilter.UnsharpMask(radius=2, percent=65, threshold=2))


def _fit(draw: ImageDraw.ImageDraw, text: str, fonts: list[str], start: int, max_w: float, min_size: int):
    size = start
    while size > min_size:
        f = _font(fonts, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return _font(fonts, min_size)


def _wrap(draw, text: str, font, max_w: float, max_lines: int) -> list[str]:
    words, lines, line = text.split(), [], ""
    for w in words:
        trial = f"{line} {w}".strip()
        if line and draw.textlength(trial, font=font) > max_w:
            lines.append(line)
            line = w
        else:
            line = trial
    lines.append(line)
    return lines[:max_lines]


def _bottom_gradient(img: Image.Image, height_share: float = 0.52, max_alpha: int = 195,
                     tint: tuple[int, int, int] = (4, 6, 12)) -> Image.Image:
    """Apply a smooth dark gradient at the bottom so lower-third typography pops cleanly."""
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    y0 = int(H * (1.0 - height_share))
    span = max(1, H - y0)
    for y in range(y0, H):
        t = ((y - y0) / span) ** 1.45
        od.line([(0, y), (W, y)], fill=(*tint, int(max_alpha * t)))
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def _top_gradient(img: Image.Image, height_share: float = 0.30, max_alpha: int = 135,
                  tint: tuple[int, int, int] = (4, 6, 12)) -> Image.Image:
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    y1 = int(H * height_share)
    for y in range(0, y1):
        t = (1.0 - y / max(1, y1)) ** 1.5
        od.line([(0, y), (W, y)], fill=(*tint, int(max_alpha * t)))
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def _draw_pill(img: Image.Image, text: str, x: int, y: int, align: str = "left",
               bg: tuple[int, int, int, int] = (12, 16, 26, 185),
               border: tuple[int, int, int, int] = (255, 255, 255, 90),
               fg: tuple[int, int, int, int] = (255, 255, 255, 245),
               font_size: int = 28) -> Image.Image:
    if not text:
        return img
    rgba = img.convert("RGBA")
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f = _font(_BOLD, font_size)
    tw = int(d.textlength(text, font=f))
    pad_x, pad_y = 22, 11
    bw, bh = tw + pad_x * 2, font_size + pad_y * 2
    bx = x if align == "left" else (x - bw if align == "right" else x - bw // 2)
    d.rounded_rectangle([bx, y, bx + bw, y + bh], radius=bh // 2, fill=bg, outline=border, width=2)
    d.text((bx + pad_x, y + pad_y - 2), text, font=f, fill=fg)
    return Image.alpha_composite(rgba, ov).convert("RGB")


def _shadowed_text(base: Image.Image, lines: list[tuple[str, ImageFont.FreeTypeFont, float]],
                   blur: float = 9.0, align: str = "center", margin_x: int = 64,
                   color: tuple[int, int, int, int] = (255, 255, 255, 255)) -> Image.Image:
    """Draw lines with a soft blurred shadow + a tight drop shadow (no boxes)."""
    shadow = Image.new("L", base.size, 0)
    text = Image.new("RGBA", base.size, (0, 0, 0, 0))
    sd, td = ImageDraw.Draw(shadow), ImageDraw.Draw(text)
    for content, font, y in lines:
        tw = td.textlength(content, font=font)
        x = (W - tw) / 2 if align == "center" else (margin_x if align == "left" else W - margin_x - tw)
        sd.text((x, y + 3), content, font=font, fill=215)
        td.text((x + 2, y + 3), content, font=font, fill=(0, 0, 0, 130))
        td.text((x, y), content, font=font, fill=color)
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    out = Image.composite(Image.new("RGB", base.size, (0, 0, 0)), base,
                          shadow.point(lambda v: int(v * 0.58)))
    out.paste(text, (0, 0), text)
    return out


def _render_classic(img: Image.Image, label: str, sub: str) -> Image.Image:
    band = Image.new("L", (W, H), 0)
    ImageDraw.Draw(band).ellipse((W * 0.08, H * 0.18, W * 0.92, H * 0.78), fill=120)
    band = band.filter(ImageFilter.GaussianBlur(90))
    img = Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), img, band.point(lambda v: int(v * 0.6)))
    draw = ImageDraw.Draw(img)
    title = " ".join(str(label or "").upper().split()) or "RELAXING MUSIC"
    probe = _font(_BOLD, 100)

    def _size_for(text: str, share: float) -> int:
        return int(100 * (W * share) / max(1.0, draw.textlength(text, font=probe)))

    one = _size_for(title, 0.78)
    if one >= 88 or " " not in title:
        tlines, size = [title], min(150, one)
    else:
        tlines = _wrap(draw, title, _font(_BOLD, 110), W * 0.86, 2)
        size = min(130, _size_for(max(tlines, key=lambda t: draw.textlength(t, font=probe)), 0.70))
    tfont = _fit(draw, max(tlines, key=lambda t: draw.textlength(t, font=probe)), _BOLD,
                 max(64, size), W * 0.88, 56)
    sub = " ".join(str(sub or "").split())
    sfont = _fit(draw, sub, _SEMI, 46, W * 0.80, 30) if sub else None

    t_h = tfont.size * 1.08
    block = t_h * len(tlines) + ((sfont.size * 1.5) if sfont else 0)
    y = H * 0.47 - block / 2
    rows = []
    for ln in tlines:
        rows.append((ln, tfont, y))
        y += t_h
    if sfont:
        rows.append((sub, sfont, y + sfont.size * 0.25))
    return _shadowed_text(img, rows)


def _render_cozy_ambience(img: Image.Image, label: str, sub: str, badge: str) -> Image.Image:
    """Ambient Renders / Nomadic Ambience: hero scene breathes, sleek top badge + lower-left title."""
    img = _top_gradient(img, 0.22, 100)
    img = _bottom_gradient(img, 0.48, 205, tint=(8, 7, 10))
    if badge:
        img = _draw_pill(img, badge.upper(), 48, 42, align="left",
                         bg=(16, 14, 18, 190), border=(255, 215, 155, 130),
                         fg=(255, 240, 210, 255), font_size=26)
    draw = ImageDraw.Draw(img)
    title = " ".join(str(label or "").upper().split()) or "COZY RAIN AMBIENCE"
    tfont = _fit(draw, title, _BOLD, 92, W - 128, 48)
    sfont = _fit(draw, sub, _SEMI, 38, W - 128, 26) if sub else None
    y = H - 64 - (sfont.size + 18 if sfont else 0) - tfont.size
    rows = [(title, tfont, y)]
    if sfont:
        rows.append((sub, sfont, y + tfont.size + 14))
    return _shadowed_text(img, rows, blur=10.0, align="left", margin_x=54)


def _render_scenic_4k(img: Image.Image, label: str, sub: str, badge: str) -> Image.Image:
    """Scenic Relaxation / 4K Relaxation: clean cinematic photo, 4K badge top-right, lower-third title."""
    img = _top_gradient(img, 0.20, 95)
    img = _bottom_gradient(img, 0.44, 190, tint=(4, 10, 16))
    pill_text = badge.upper() if badge else "4K ULTRA HD"
    img = _draw_pill(img, pill_text, W - 46, 40, align="right",
                     bg=(8, 14, 22, 190), border=(180, 230, 255, 140),
                     fg=(255, 255, 255, 255), font_size=26)
    draw = ImageDraw.Draw(img)
    title = " ".join(str(label or "").upper().split()) or "SCENIC RELAXATION 4K"
    tfont = _fit(draw, title, _BOLD, 98, W * 0.86, 52)
    sfont = _fit(draw, sub, _SEMI, 36, W * 0.80, 26) if sub else None
    y = H - 62 - (sfont.size + 18 if sfont else 0) - tfont.size
    rows = [(title, tfont, y)]
    if sfont:
        rows.append((sub, sfont, y + tfont.size + 14))
    return _shadowed_text(img, rows, blur=10.0, align="center")


def _render_deep_sleep(img: Image.Image, label: str, sub: str, badge: str) -> Image.Image:
    """Soothing Relaxation / Meditative Mind / SleepTube: refined typography + gold-soft pill."""
    img = _top_gradient(img, 0.25, 110, tint=(6, 8, 22))
    img = _bottom_gradient(img, 0.50, 210, tint=(6, 8, 22))
    if badge:
        img = _draw_pill(img, badge.upper(), W // 2, 46, align="center",
                         bg=(16, 18, 42, 185), border=(240, 212, 140, 150),
                         fg=(255, 238, 192, 255), font_size=26)
    draw = ImageDraw.Draw(img)
    title = " ".join(str(label or "").upper().split()) or "DEEP SLEEP MUSIC"
    tfont = _fit(draw, title, _SERIF, 96, W * 0.86, 50)
    sfont = _fit(draw, sub, _SEMI, 38, W * 0.82, 26) if sub else None
    y = H - 68 - (sfont.size + 20 if sfont else 0) - tfont.size
    rows = [(title, tfont, y)]
    if sfont:
        rows.append((sub, sfont, y + tfont.size + 16))
    return _shadowed_text(img, rows, blur=11.0, align="center", color=(255, 252, 245, 255))


def _render_quran(img: Image.Image, label: str, sub: str, badge: str) -> Image.Image:
    """Omar Hisham Al Arabi / Islam Sobhi: serene indigo-gold aesthetic with hairline frame."""
    img = _top_gradient(img, 0.26, 130, tint=(4, 10, 18))
    img = _bottom_gradient(img, 0.55, 220, tint=(4, 10, 18))
    # Subtle golden border frame
    rgba = img.convert("RGBA")
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    od.rounded_rectangle([24, 24, W - 24, H - 24], radius=16, outline=(222, 188, 108, 145), width=2)
    img = Image.alpha_composite(rgba, ov).convert("RGB")
    if badge:
        img = _draw_pill(img, badge.upper(), W // 2, 48, align="center",
                         bg=(8, 22, 34, 200), border=(222, 188, 108, 165),
                         fg=(245, 225, 165, 255), font_size=25)
    draw = ImageDraw.Draw(img)
    title = " ".join(str(label or "").upper().split()) or "QURAN RECITATION"
    tfont = _fit(draw, title, _SERIF, 88, W * 0.84, 48)
    sfont = _fit(draw, sub, _SEMI, 36, W * 0.80, 26) if sub else None
    y = H - 78 - (sfont.size + 20 if sfont else 0) - tfont.size
    rows = [(title, tfont, y)]
    if sfont:
        rows.append((sub, sfont, y + tfont.size + 16))
    return _shadowed_text(img, rows, blur=11.0, align="center", color=(252, 244, 220, 255))


def make_thumbnail(images: list[Path], label: str, sub: str, dest: Path,
                   style: str = "classic", mood: str = "day",
                   scores: dict[str, float] | None = None,
                   badge: str = "") -> Path:
    """
    Generate a 1280x720 YouTube thumbnail under 2 MB.
    *style*: classic | cozy_ambience | scenic_4k | deep_sleep | quran
    *mood*: expected theme mood used by pick_cover when selecting from *images*
    *scores*: optional Vision QA scores keyed by image filename
    *badge*: optional corner/top pill text (e.g. '8 HOURS • 4K' or '432 Hz • 8 HRS')
    """
    from thumb import save_thumbnail_jpeg
    cover = pick_cover(images, mood=mood, scores=scores)
    img = grade(_cover_crop(Image.open(cover).convert("RGB")), style=style)
    sub_clean = " ".join(str(sub or "").split())

    if style == "cozy_ambience":
        img = _render_cozy_ambience(img, label, sub_clean, badge)
    elif style == "scenic_4k":
        img = _render_scenic_4k(img, label, sub_clean, badge)
    elif style == "deep_sleep":
        img = _render_deep_sleep(img, label, sub_clean, badge)
    elif style == "quran":
        img = _render_quran(img, label, sub_clean, badge)
    else:
        img = _render_classic(img, label, sub_clean)

    dest.parent.mkdir(parents=True, exist_ok=True)
    save_thumbnail_jpeg(img, dest)
    return dest
