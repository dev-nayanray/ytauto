"""
Calm thumbnail for meditation videos: the clearest image of the set, a soft
vignette, a short label (e.g. "DEEP SLEEP") and the length badge ("1 HOUR").
Kept under YouTube's 2 MB limit via thumb.save_thumbnail_jpeg.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

_SERIF = [
    r"C:\Windows\Fonts\georgiab.ttf", r"C:\Windows\Fonts\georgia.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
]
_SANS = [
    r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]


def _font(candidates: list[str], size: int):
    for c in candidates:
        if Path(c).exists():
            try:
                return ImageFont.truetype(c, size)
            except OSError:
                continue
    return ImageFont.load_default()


def pick_cover(images: list[Path]) -> Path:
    """Brightest image with good contrast — reads best at thumbnail size."""
    def score(p: Path) -> float:
        st = ImageStat.Stat(Image.open(p).convert("L").resize((160, 90)))
        return min(st.mean[0], 170) + st.stddev[0] * 1.5
    return max(images, key=score)


def make_thumbnail(images: list[Path], label: str, length: str, dest: Path) -> Path:
    from thumb import save_thumbnail_jpeg
    W, H = 1280, 720
    img = Image.open(pick_cover(images)).convert("RGB")
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale + 0.5), int(img.height * scale + 0.5)), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    img = img.crop((left, top, left + W, top + H))

    # Soft vignette so white text stays readable on bright images.
    vig = Image.new("L", (W, H), 0)
    ImageDraw.Draw(vig).ellipse((-W * 0.25, -H * 0.35, W * 1.25, H * 1.35), fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(120))
    img = Image.composite(img, Image.new("RGB", (W, H), (0, 0, 0)), vig)

    draw = ImageDraw.Draw(img, "RGBA")
    title_font = _font(_SERIF, 92)
    words = label.upper().split()
    lines, line = [], ""
    for w in words:                                   # wrap to 2 lines max
        trial = f"{line} {w}".strip()
        if draw.textlength(trial, font=title_font) > W * 0.82 and line:
            lines.append(line)
            line = w
        else:
            line = trial
    lines.append(line)
    lines = lines[:2]
    y = H * 0.40 - len(lines) * 55
    for ln in lines:
        tw = draw.textlength(ln, font=title_font)
        x = (W - tw) / 2
        draw.text((x + 3, y + 3), ln, font=title_font, fill=(0, 0, 0, 140))
        draw.text((x, y), ln, font=title_font, fill=(255, 255, 255, 240))
        y += 110

    badge_font = _font(_SANS, 44)
    text = length.upper()
    tw = draw.textlength(text, font=badge_font)
    bx, by = (W - tw) / 2 - 28, y + 20
    draw.rounded_rectangle((bx, by, bx + tw + 56, by + 70), radius=35, fill=(255, 255, 255, 60),
                           outline=(255, 255, 255, 170), width=2)
    draw.text((bx + 28, by + 10), text, font=badge_font, fill=(255, 255, 255, 235))
    dest.parent.mkdir(parents=True, exist_ok=True)
    save_thumbnail_jpeg(img, dest)
    return dest
