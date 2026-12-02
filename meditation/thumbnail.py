"""
Thumbnail for meditation videos, in the style that performs on top sleep /
relaxing-music channels: a real, bright, detailed scene (a frame of the
video's own footage) with gentle cinematic grading, one big bold white title
in clean sans-serif capitals ("RAIN & PIANO") and a short benefit line under
it ("music for deep sleep, stress relief") — soft shadows, no boxes, no clutter.
Kept under YouTube's 2 MB limit via thumb.save_thumbnail_jpeg.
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


def score_cover(img: Image.Image) -> float:
    """Bright, detailed, not washed-out frames read best at thumbnail size."""
    g = img.convert("L").resize((160, 90))
    st = ImageStat.Stat(g)
    edges = ImageStat.Stat(g.filter(ImageFilter.FIND_EDGES)).mean[0]
    mean = st.mean[0]
    exposure = -abs(mean - 115) * 0.6                  # mid-bright is best; very dark/bright loses
    return exposure + st.stddev[0] * 0.8 + edges * 2.0


def pick_cover(images: list[Path]) -> Path:
    return max(images, key=lambda p: score_cover(Image.open(p)))


def _cover_crop(img: Image.Image) -> Image.Image:
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale + 0.5), int(img.height * scale + 0.5)), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def grade(img: Image.Image) -> Image.Image:
    """Gentle 'cinematic' polish: lift dark frames, a little contrast, colour and sharpness."""
    mean = ImageStat.Stat(img.convert("L")).mean[0]
    if mean < 85:                                       # night footage is too dark at thumbnail size
        img = ImageEnhance.Brightness(img).enhance(min(1.45, 100 / max(mean, 30)))
    img = ImageEnhance.Contrast(img).enhance(1.08)
    img = ImageEnhance.Color(img).enhance(1.12)
    return img.filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=2))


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


def _shadowed_text(base: Image.Image, lines: list[tuple[str, ImageFont.FreeTypeFont, float]],
                   blur: float = 9.0) -> Image.Image:
    """Draw centred lines with a soft blurred shadow + a tight drop shadow (no boxes)."""
    shadow = Image.new("L", base.size, 0)
    text = Image.new("RGBA", base.size, (0, 0, 0, 0))
    sd, td = ImageDraw.Draw(shadow), ImageDraw.Draw(text)
    for content, font, y in lines:
        x = (W - td.textlength(content, font=font)) / 2
        sd.text((x, y + 3), content, font=font, fill=210)
        td.text((x + 2, y + 3), content, font=font, fill=(0, 0, 0, 120))
        td.text((x, y), content, font=font, fill=(255, 255, 255, 255))
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    out = Image.composite(Image.new("RGB", base.size, (0, 0, 0)), base,
                          shadow.point(lambda v: int(v * 0.55)))
    out.paste(text, (0, 0), text)
    return out


def make_thumbnail(images: list[Path], label: str, sub: str, dest: Path) -> Path:
    """*label* = big title (e.g. 'RAIN & PIANO'); *sub* = benefit line (e.g. 'music for deep sleep')."""
    from thumb import save_thumbnail_jpeg
    img = grade(_cover_crop(Image.open(pick_cover(images)).convert("RGB")))

    # A soft, wide darkening band behind the text keeps white letters readable on any scene
    # without the "boxed" look.
    band = Image.new("L", (W, H), 0)
    ImageDraw.Draw(band).ellipse((W * 0.08, H * 0.18, W * 0.92, H * 0.78), fill=120)
    band = band.filter(ImageFilter.GaussianBlur(90))
    img = Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), img, band.point(lambda v: int(v * 0.6)))

    draw = ImageDraw.Draw(img)
    title = " ".join(str(label or "").upper().split()) or "RELAXING MUSIC"
    probe = _font(_BOLD, 100)

    def _size_for(text: str, share: float) -> int:     # px so *text* spans *share* of the width
        return int(100 * (W * share) / max(1.0, draw.textlength(text, font=probe)))
    # One line (like top channels: "DEEP SLEEP MUSIC") unless it would get too small, then two.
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
    img = _shadowed_text(img, rows)
    dest.parent.mkdir(parents=True, exist_ok=True)
    save_thumbnail_jpeg(img, dest)
    return dest
