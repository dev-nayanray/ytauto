"""
Generates a 1 280 × 720 JPEG thumbnail:
  1. Extracts a representative frame from the assembled video via FFmpeg.
  2. Applies one of 4 rotating styles based on the hash of the title.
  3. Overlays the video title in large white bold text (wrapped, max 3 lines).
  4. Adds a channel branding label.

Styles:
  0 — NUMBER PUNCH   (yellow accent, giant number on left)
  1 — BOLD HEADLINE  (strong gradient, accent bar, centered title)
  2 — SPLIT SCREEN   (dark left panel 40% / video right 60%)
  3 — ALERT STYLE    (red/orange scheme, "MUST KNOW" badge)

Font fallback chain: Arial Bold → Arial → Segoe UI → PIL default.
"""
import logging
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from config import FFMPEG_EXE

logger = logging.getLogger(__name__)

THUMB_W = 1_280
THUMB_H = 720
MARGIN = 55
TITLE_SIZE = 72
BRAND_SIZE = 32
FRAME_SEEK = "00:00:05"   # extract frame at this timestamp
BRAND_LABEL = "CODE CREATIVITY BD"

_FONT_CANDIDATES = [
    # Windows
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    # Linux / Docker (fonts-liberation, fonts-freefont-ttf, fonts-dejavu-core)
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def create_thumbnail(video_path: Path, title: str, output_path: Path) -> None:
    """
    Generate a thumbnail from *video_path* with *title* overlaid.
    Skips generation if *output_path* already exists.

    v3: routes through the Thumbnail AI engine (10 concepts — varying both
    source frame and template style — scored on contrast/mobile-legibility
    plus an actual vision-model read of each rendered image, see
    run_thumbnail_engine below). Falls back to the original single-style,
    hash-selected render if the engine produces nothing (e.g. FFmpeg frame
    extraction fails entirely) — thumbnail generation must never come up
    empty.
    """
    if output_path.exists():
        logger.info(f"Thumbnail cache hit → {output_path}")
        return

    slug = output_path.parent.name
    work_dir = output_path.parent / "thumb_concepts"
    try:
        result = run_thumbnail_engine(video_path, title, slug, work_dir, output_path)
        if result.get("top") is not None:
            logger.info(f"Thumbnail saved → {output_path}")
            return
    except Exception as exc:
        logger.warning(f"Thumbnail AI engine failed, falling back to single-style render: {exc}")

    frame_path = output_path.parent / "_tmp_frame.jpg"
    try:
        _extract_frame(video_path, frame_path)
        img = _build_thumbnail(frame_path, title)
        save_thumbnail_jpeg(img, output_path)
        logger.info(f"Thumbnail saved (fallback single-style) → {output_path}")
    finally:
        frame_path.unlink(missing_ok=True)


# ── Internal helpers ───────────────────────────────────────────────────────────

def _extract_frame(video_path: Path, dest: Path) -> None:
    subprocess.run(
        [
            FFMPEG_EXE, "-y",
            "-ss", FRAME_SEEK,
            "-i", str(video_path),
            "-vframes", "1",
            "-vf",
            (
                f"scale={THUMB_W}:{THUMB_H}:"
                "force_original_aspect_ratio=increase,"
                f"crop={THUMB_W}:{THUMB_H}"
            ),
            str(dest),
        ],
        capture_output=True,
        check=True,
    )


def _style_index(title: str) -> int:
    """Return a style index 0-3 based on a stable hash of the title.

    (Python's built-in hash() of a str is randomized per process, so the
    "same title → same style" promise didn't hold across runs.)
    """
    import zlib
    return zlib.crc32(title.encode("utf-8")) % 4


YOUTUBE_THUMB_MAX_BYTES = 2_000_000   # YouTube rejects custom thumbnails over 2 MB


def save_thumbnail_jpeg(img: Image.Image, path: Path) -> None:
    """Save as JPEG, lowering quality until it fits YouTube's 2 MB limit."""
    import io
    rgb = img.convert("RGB")
    while True:
        for quality in (95, 90, 85, 80, 72, 65):
            buf = io.BytesIO()
            rgb.save(buf, "JPEG", quality=quality, optimize=True)
            if buf.tell() <= YOUTUBE_THUMB_MAX_BYTES:
                path.write_bytes(buf.getvalue())
                return
        if rgb.width <= 640:          # YouTube's minimum recommended width
            path.write_bytes(buf.getvalue())
            return
        # Still too big even at low quality (extremely noisy image): scale down.
        rgb = rgb.resize((int(rgb.width * 0.85), int(rgb.height * 0.85)), Image.LANCZOS)


def _build_thumbnail(frame_path: Path, title: str) -> Image.Image:
    style = _style_index(title)
    img = Image.open(frame_path).convert("RGB").resize((THUMB_W, THUMB_H), Image.LANCZOS)

    if style == 0:
        return _style_number_punch(img, title)
    elif style == 1:
        return _style_bold_headline(img, title)
    elif style == 2:
        return _style_split_screen(img, title)
    else:
        return _style_alert(img, title)


def _gradient_overlay(img: Image.Image) -> Image.Image:
    """Dark gradient rising from the bottom two-thirds of the image."""
    overlay = Image.new("RGBA", (THUMB_W, THUMB_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    start_y = THUMB_H // 3  # gradient begins at 1/3 from the top
    for y in range(THUMB_H):
        if y < start_y:
            alpha = 0
        else:
            progress = (y - start_y) / (THUMB_H - start_y)
            alpha = int(200 * (progress ** 0.8))
        draw.line([(0, y), (THUMB_W, y)], fill=(0, 0, 0, alpha))
    result = Image.alpha_composite(img.convert("RGBA"), overlay)
    return result.convert("RGB")


def _draw_text_outlined(
    draw: ImageDraw.ImageDraw,
    pos: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple,
    outline: tuple = (0, 0, 0),
    outline_width: int = 3,
) -> None:
    """Draw text with a solid outline for readability."""
    x, y = pos
    for dx in range(-outline_width, outline_width + 1):
        for dy in range(-outline_width, outline_width + 1):
            if dx != 0 or dy != 0:
                draw.text((x + dx, y + dy), text, font=font, fill=outline)
    draw.text((x, y), text, font=font, fill=fill)


# ── Style 0: NUMBER PUNCH ──────────────────────────────────────────────────────

def _style_number_punch(img: Image.Image, title: str) -> Image.Image:
    """Bright yellow accent with big number on left, title text on right."""
    img = _gradient_overlay(img)
    draw = ImageDraw.Draw(img)

    # Extract first number from title, fall back to "NEW"
    match = re.search(r'\b(\d+)\b', title)
    number_str = match.group(1) if match else "NEW"

    font_number = _font(200)
    font_title = _font(TITLE_SIZE)
    font_brand = _font(BRAND_SIZE)

    # Left side: giant yellow number
    num_w = draw.textbbox((0, 0), number_str, font=font_number)[2]
    num_x = MARGIN
    num_y = THUMB_H // 2 - 110
    _draw_text_outlined(draw, (num_x, num_y), number_str, font_number,
                        fill=(255, 220, 0), outline=(0, 0, 0), outline_width=6)

    # Vertical divider line
    divider_x = num_x + num_w + 30
    draw.line([(divider_x, MARGIN), (divider_x, THUMB_H - MARGIN)],
              fill=(255, 220, 0, 180), width=4)

    # Right side: title text
    right_margin = divider_x + 30
    max_w = THUMB_W - right_margin - MARGIN
    lines = _wrap(draw, title, font_title, max_w)[:3]
    line_h = TITLE_SIZE + 14
    total_h = line_h * len(lines)
    y = THUMB_H // 2 - total_h // 2
    for line in lines:
        _draw_text_outlined(draw, (right_margin, y), line, font_title,
                            fill=(255, 255, 255), outline=(0, 0, 0), outline_width=3)
        y += line_h

    # Brand label top-right
    brand_w = draw.textbbox((0, 0), BRAND_LABEL, font=font_brand)[2]
    _draw_text_outlined(draw, (THUMB_W - brand_w - MARGIN, MARGIN), BRAND_LABEL,
                        font_brand, fill=(255, 220, 0), outline=(0, 0, 0), outline_width=2)

    return img


# ── Style 1: BOLD HEADLINE ─────────────────────────────────────────────────────

def _style_bold_headline(img: Image.Image, title: str) -> Image.Image:
    """Stronger dark gradient, accent bar at top, title centered in bottom 40%."""
    # Stronger gradient (80% opacity at bottom)
    overlay = Image.new("RGBA", (THUMB_W, THUMB_H), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    start_y = THUMB_H // 4
    for y in range(THUMB_H):
        if y < start_y:
            alpha = 0
        else:
            progress = (y - start_y) / (THUMB_H - start_y)
            alpha = int(204 * (progress ** 0.7))  # ~80% at bottom
        draw_ov.line([(0, y), (THUMB_W, y)], fill=(0, 0, 0, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    draw = ImageDraw.Draw(img)
    font_title = _font(TITLE_SIZE)
    font_brand = _font(BRAND_SIZE)

    # Accent bar at top (gradient yellow→orange)
    for x in range(THUMB_W):
        t = x / THUMB_W
        r = int(255 * (1 - t) + 255 * t)
        g = int(220 * (1 - t) + 140 * t)
        b = int(0 * (1 - t) + 0 * t)
        draw.line([(x, 0), (x, 4)], fill=(r, g, b))

    # Title centered in bottom 40%
    bottom_zone_y = int(THUMB_H * 0.60)
    lines = _wrap(draw, title, font_title, THUMB_W - 2 * MARGIN)[:3]
    line_h = TITLE_SIZE + 14
    total_h = line_h * len(lines)
    y = bottom_zone_y + (THUMB_H - bottom_zone_y - total_h) // 2
    for line in lines:
        text_w = draw.textbbox((0, 0), line, font=font_title)[2]
        x = (THUMB_W - text_w) // 2
        _draw_text_outlined(draw, (x, y), line, font_title,
                            fill=(255, 255, 255), outline=(0, 0, 0), outline_width=3)
        y += line_h

    # "AI & TECH" brand label with yellow background pill
    brand_text = BRAND_LABEL
    brand_w = draw.textbbox((0, 0), brand_text, font=font_brand)[2]
    brand_h = BRAND_SIZE + 10
    pill_x, pill_y = MARGIN, MARGIN
    draw.rounded_rectangle(
        [pill_x - 8, pill_y - 4, pill_x + brand_w + 8, pill_y + brand_h],
        radius=8, fill=(255, 220, 0)
    )
    draw.text((pill_x, pill_y), brand_text, font=font_brand, fill=(0, 0, 0))

    return img


# ── Style 2: SPLIT SCREEN ─────────────────────────────────────────────────────

def _style_split_screen(img: Image.Image, title: str) -> Image.Image:
    """Dark left panel 40%, video frame right 60%."""
    result = img.copy()
    draw = ImageDraw.Draw(result)

    font_title = _font(TITLE_SIZE)
    font_brand = _font(BRAND_SIZE)

    # Left panel: dark gradient (dark blue to black)
    panel_w = int(THUMB_W * 0.42)
    left_panel = Image.new("RGBA", (panel_w, THUMB_H), (0, 0, 0, 0))
    ld = ImageDraw.Draw(left_panel)
    for x in range(panel_w):
        t = x / panel_w
        # dark blue at left → black at right
        r = int(8 * (1 - t))
        g = int(12 * (1 - t))
        b = int(35 * (1 - t))
        alpha = int(230 * (1 - t * 0.3))
        ld.line([(x, 0), (x, THUMB_H)], fill=(r, g, b, alpha))

    canvas = Image.new("RGBA", (THUMB_W, THUMB_H), (0, 0, 0, 0))
    canvas.paste(left_panel, (0, 0))
    result = Image.alpha_composite(result.convert("RGBA"), canvas)
    result = result.convert("RGB")
    draw = ImageDraw.Draw(result)

    # Title text in left panel
    max_w = panel_w - 2 * MARGIN
    lines = _wrap(draw, title, font_title, max_w)[:3]
    line_h = TITLE_SIZE + 14
    total_h = line_h * len(lines)
    y = THUMB_H // 2 - total_h // 2
    for line in lines:
        _draw_text_outlined(draw, (MARGIN, y), line, font_title,
                            fill=(255, 255, 255), outline=(0, 0, 0), outline_width=3)
        y += line_h

    # Brand label bottom-left
    brand_y = THUMB_H - MARGIN - BRAND_SIZE - 8
    _draw_text_outlined(draw, (MARGIN, brand_y), BRAND_LABEL, font_brand,
                        fill=(255, 220, 0), outline=(0, 0, 0), outline_width=2)

    # Vertical accent line between panels
    draw.line([(panel_w, 0), (panel_w, THUMB_H)], fill=(255, 220, 0), width=3)

    return result


# ── Style 3: ALERT STYLE ──────────────────────────────────────────────────────

def _style_alert(img: Image.Image, title: str) -> Image.Image:
    """Red/orange color scheme with alert badge."""
    # Red gradient overlay on bottom 50%
    overlay = Image.new("RGBA", (THUMB_W, THUMB_H), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    start_y = THUMB_H // 2
    for y in range(THUMB_H):
        if y < start_y:
            alpha = 0
        else:
            progress = (y - start_y) / (THUMB_H - start_y)
            alpha = int(200 * (progress ** 0.75))
        draw_ov.line([(0, y), (THUMB_W, y)], fill=(180, 20, 20, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    draw = ImageDraw.Draw(img)
    font_title = _font(TITLE_SIZE)
    font_brand = _font(BRAND_SIZE)
    font_badge = _font(28)

    # Title in white with red shadow
    lines = _wrap(draw, title, font_title, THUMB_W - 2 * MARGIN)[:3]
    line_h = TITLE_SIZE + 14
    total_h = line_h * len(lines)
    y = THUMB_H - MARGIN - total_h
    for line in lines:
        # Red shadow
        _draw_text_outlined(draw, (MARGIN + 4, y + 4), line, font_title,
                            fill=(200, 0, 0), outline=(0, 0, 0), outline_width=1)
        # White text
        _draw_text_outlined(draw, (MARGIN, y), line, font_title,
                            fill=(255, 255, 255), outline=(0, 0, 0), outline_width=3)
        y += line_h

    # "MUST KNOW" badge in top-right corner
    badge_text = "MUST KNOW"
    bw = draw.textbbox((0, 0), badge_text, font=font_badge)[2]
    bh = 28 + 14
    bx = THUMB_W - bw - MARGIN - 16
    by = MARGIN
    draw.rounded_rectangle([bx - 8, by - 4, bx + bw + 8, by + bh],
                            radius=6, fill=(220, 30, 30))
    draw.text((bx, by), badge_text, font=font_badge, fill=(255, 255, 255))

    # Brand label top-left
    _draw_text_outlined(draw, (MARGIN, MARGIN), BRAND_LABEL, font_brand,
                        fill=(255, 180, 50), outline=(0, 0, 0), outline_width=2)

    return img


# ── Style 4: TRENDING BOLD ─────────────────────────────────────────────────────

def _style_trending_bold(img: Image.Image, title: str) -> Image.Image:
    """
    High-contrast 'trending' aesthetic: a solid saturated color banner
    (not a gradient) behind huge condensed caps text, plus a circular
    pointer badge — the bold, minimal-clutter look common across current
    trending tech/finance/how-to thumbnails, distinct from the more
    editorial gradient-overlay styles above. Solid color (not gradient)
    is deliberate — it holds contrast at the ~120px mobile-feed size where
    a gradient can wash out.
    """
    img = img.convert("RGB")

    banner_h = int(THUMB_H * 0.38)
    banner_y = THUMB_H - banner_h
    accent = (255, 214, 10)  # saturated yellow — reads at high contrast against most video content
    # Fully opaque (not a semi-transparent overlay) — a source frame that
    # already has burned-in captions or bright detail can otherwise ghost
    # through a translucent banner and muddy the text underneath it.
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, banner_y, THUMB_W, THUMB_H], fill=accent)

    font_title = _font(TITLE_SIZE + 10)
    lines = _wrap(draw, title.upper(), font_title, THUMB_W - 2 * MARGIN)[:2]
    line_h = (TITLE_SIZE + 10) + 10
    total_h = line_h * len(lines)
    y = banner_y + max(0, (banner_h - total_h) // 2)
    for line in lines:
        text_w = draw.textbbox((0, 0), line, font=font_title)[2]
        x = (THUMB_W - text_w) // 2
        _draw_text_outlined(draw, (x, y), line, font_title,
                            fill=(15, 15, 15), outline=(255, 255, 255), outline_width=2)
        y += line_h

    # Circular pointer badge, top-right — the arrow/circle callout common to
    # trending thumbnails, giving the eye one extra focal point.
    r = 70
    cx, cy = THUMB_W - MARGIN - r, MARGIN + r
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(230, 30, 30), outline=(255, 255, 255), width=6)
    font_arrow = _font(64)
    arrow = "▲"
    aw = draw.textbbox((0, 0), arrow, font=font_arrow)[2]
    draw.text((cx - aw // 2, cy - 38), arrow, font=font_arrow, fill=(255, 255, 255))

    font_brand = _font(BRAND_SIZE)
    brand_w = draw.textbbox((0, 0), BRAND_LABEL, font=font_brand)[2]
    draw.rounded_rectangle([MARGIN - 8, MARGIN - 4, MARGIN + brand_w + 8, MARGIN + BRAND_SIZE + 10],
                            radius=8, fill=(0, 0, 0))
    draw.text((MARGIN, MARGIN), BRAND_LABEL, font=font_brand, fill=(255, 214, 10))

    return img


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except (IOError, OSError):
            continue
    return ImageFont.load_default()


def _wrap(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_w: int,
) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = (current + " " + word).strip()
        w = draw.textbbox((0, 0), candidate, font=font)[2]
        if w <= max_w:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


# ═════════════════════════════════════════════════════════════════════════════
# Thumbnail AI — generate multiple concepts, score, select best
#
# Why this exists
# ----------------
# v1/v2 rendered exactly one thumbnail per video: a single stock frame always
# extracted at a fixed 5-second timestamp, with a template style chosen by
# hash(title) % 4 — a deterministic but arbitrary choice, not a decision.
# That's root cause #7 in the v2 audit. This generates up to N_CONCEPTS_DEFAULT
# candidates (varying both the source frame — different moments in the video —
# and the template style), scores every one on programmatic signals (contrast,
# simulated-mobile-size legibility) blended with an actual vision-model read
# of the rendered image (emotional strength, curiosity, predicted CTR), and
# only ships the highest scorer. Every candidate is persisted to db.variants
# (kind="thumbnail") so rejected concepts stay auditable, and Image
# generation with a real foreground face/subject is intentionally NOT
# attempted here — that requires a dedicated image-generation API this
# codebase doesn't have configured yet (see the v2 audit's "Future AI
# Upgrades" section); this engine works with what the pipeline already has
# (FFmpeg stock frames + PIL) and makes the best possible decision among them.
# ═════════════════════════════════════════════════════════════════════════════
import base64
import json as _json

from PIL import ImageFilter, ImageStat

import db
from config import ANTHROPIC_API_KEY, CLAUDE_MODEL, FFPROBE_EXE

N_CONCEPTS_DEFAULT = 10
_FRAME_TIMESTAMP_FRACTIONS = (0.08, 0.25, 0.45, 0.65, 0.85)
_ALL_STYLES = (
    ("number_punch", _style_number_punch),
    ("bold_headline", _style_bold_headline),
    ("split_screen", _style_split_screen),
    ("alert", _style_alert),
    ("trending_bold", _style_trending_bold),
)


def _probe_duration_s(video_path: Path) -> float:
    try:
        result = subprocess.run(
            [FFPROBE_EXE, "-v", "quiet", "-print_format", "json", "-show_format", str(video_path)],
            capture_output=True, text=True, check=True,
        )
        return float(_json.loads(result.stdout)["format"]["duration"])
    except Exception as exc:
        logger.debug(f"duration probe failed for {video_path}: {exc}")
        return 60.0   # safe fallback — still produces a usable timestamp


def _extract_frame_at(video_path: Path, dest: Path, seek_seconds: float) -> bool:
    h, rem = divmod(int(max(seek_seconds, 0)), 3600)
    m, s = divmod(rem, 60)
    ts = f"{h:02d}:{m:02d}:{s:02d}"
    try:
        subprocess.run(
            [FFMPEG_EXE, "-y", "-ss", ts, "-i", str(video_path), "-vframes", "1", "-vf",
             (f"scale={THUMB_W}:{THUMB_H}:force_original_aspect_ratio=increase,"
              f"crop={THUMB_W}:{THUMB_H}"),
             str(dest)],
            capture_output=True, check=True,
        )
        return dest.exists()
    except Exception as exc:
        logger.debug(f"frame extract at {ts} failed: {exc}")
        return False


def concept_combos(frame_paths: list, styles: list, n: int) -> list[tuple]:
    """
    Up to *n* (frame_index, frame, style_name, style_fn) combinations that
    spread across BOTH frames and styles. The old frame-major order with
    [:n] meant 10 concepts used only the first 2 frames (5 styles each).
    Diagonal order: every consecutive block uses each frame once with a
    different style.
    """
    F, S = len(frame_paths), len(styles)
    pairs = [(fi, si) for fi in range(F) for si in range(S)]
    pairs.sort(key=lambda p: ((p[1] - p[0]) % S, p[0]))
    return [(fi, frame_paths[fi], styles[si][0], styles[si][1]) for fi, si in pairs[:n]]


def generate_concepts(video_path: Path, title: str, work_dir: Path,
                       n: int = N_CONCEPTS_DEFAULT) -> list[dict]:
    """
    Render up to n thumbnail concepts by combining candidate source frames
    (different moments in the video) with the 4 template styles, so concepts
    differ in visual content as well as layout/color — not just a palette swap.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    duration = _probe_duration_s(video_path)

    frame_paths: list[Path] = []
    for i, frac in enumerate(_FRAME_TIMESTAMP_FRACTIONS):
        dest = work_dir / f"_frame_{i}.jpg"
        if _extract_frame_at(video_path, dest, duration * frac):
            frame_paths.append(dest)
    if not frame_paths:
        dest = work_dir / "_frame_fallback.jpg"
        if _extract_frame_at(video_path, dest, 5.0):
            frame_paths.append(dest)
    if not frame_paths:
        return []

    concepts: list[dict] = []
    for i, (fi, frame_path, style_name, style_fn) in enumerate(concept_combos(frame_paths, _ALL_STYLES, n)):
        try:
            base = Image.open(frame_path).convert("RGB").resize((THUMB_W, THUMB_H), Image.LANCZOS)
            rendered = style_fn(base, title)
            concept_path = work_dir / f"concept_{i:02d}.jpg"
            rendered.save(str(concept_path), "JPEG", quality=92)
            concepts.append({"path": concept_path, "style": style_name, "frame_index": fi})
        except Exception as exc:
            logger.warning(f"Concept render failed ({style_name}, frame {i}): {exc}")
    logger.info(f"Thumbnail AI: rendered {len(concepts)} concepts")
    return concepts


# ── Programmatic scoring (no LLM cost, computed from real pixel data) ──────────

def _contrast_score(img: Image.Image) -> float:
    """
    Approximate text/background contrast using luminance variance in the
    band where all 4 templates place their title text — high variance
    means strong light/dark separation (legible text against its
    background), not a flat, low-contrast region.
    """
    band = img.crop((0, int(THUMB_H * 0.35), THUMB_W, THUMB_H)).convert("L")
    stat = ImageStat.Stat(band)
    stddev = stat.stddev[0] if stat.stddev else 0.0
    return round(min(100.0, stddev / 80 * 100), 1)


def _mobile_visibility_score(img: Image.Image) -> float:
    """
    Downscale to a simulated mobile-feed thumbnail size (~120px wide) and
    measure edge density after downscaling — legible bold shapes/text
    survive aggressive downscaling with visible edges; busy fine detail
    collapses into flat noise.
    """
    small = img.resize((120, 68), Image.LANCZOS).convert("L")
    edges = small.filter(ImageFilter.FIND_EDGES)
    stat = ImageStat.Stat(edges)
    mean_edge = stat.mean[0] if stat.mean else 0.0
    return round(min(100.0, mean_edge / 40 * 100), 1)


def attention_heatmap(img: Image.Image, grid: int = 8) -> list[list[float]]:
    """
    Coarse saliency approximation: edge-magnitude per grid cell, normalized
    0-1. A real signal computed from the actual rendered pixels — a
    lightweight stand-in for a full saliency model, sufficient to answer
    "where does the eye likely go first" without a heavyweight ML dependency.
    """
    edges = img.convert("L").filter(ImageFilter.FIND_EDGES)
    cell_w, cell_h = max(1, THUMB_W // grid), max(1, THUMB_H // grid)
    raw: list[list[float]] = []
    max_val = 1.0
    for gy in range(grid):
        row = []
        for gx in range(grid):
            box = (gx * cell_w, gy * cell_h, (gx + 1) * cell_w, (gy + 1) * cell_h)
            stat = ImageStat.Stat(edges.crop(box))
            val = stat.mean[0] if stat.mean else 0.0
            row.append(val)
            max_val = max(max_val, val)
        raw.append(row)
    return [[round(v / max_val, 3) for v in row] for row in raw]


def _score_concept_programmatic(image_path: Path) -> dict:
    img = Image.open(image_path).convert("RGB")
    return {
        "contrast": _contrast_score(img),
        "mobile_visibility": _mobile_visibility_score(img),
    }


# ── LLM vision scoring ───────────────────────────────────────────────────────────

def _score_concept_llm(image_path: Path, title: str, slug: str = "") -> dict:
    """Vision-model read of the actual rendered concept image, not a guess from title text alone."""
    if not ANTHROPIC_API_KEY:
        return {}
    try:
        from cost_tracker import is_anthropic_known_exhausted
        if is_anthropic_known_exhausted():
            return {}   # don't fire 10 vision calls that are known to fail
    except Exception:
        pass
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        data = base64.b64encode(image_path.read_bytes()).decode("ascii")
        prompt = f"""This is a candidate YouTube thumbnail for a video titled: "{title}"

Score it 0-100 on each, based on what you actually see in the image:
  emotional_strength — how strong is the emotional/visual pull (expression, color, drama)?
  curiosity           — does the image create a gap the title doesn't fully resolve?
  ctr_prediction       — your best estimate of how this performs vs a typical thumbnail in a tech/AI/tutorial niche
  readability          — is the text/subject legible and uncluttered at a glance?
  mobile_visibility    — would this still read clearly at ~120px wide (phone feed size)?
  trending_fit          — how well does this match the bold, high-saturation,
                          minimal-clutter, one-clear-focal-point look of
                          currently trending YouTube thumbnails (think: huge
                          condensed caps text, one strong accent color,
                          no more than one extra visual element) — as
                          opposed to a busier or more muted, editorial look?

Return ONLY JSON, no markdown:
{{"emotional_strength": 0-100, "curiosity": 0-100, "ctr_prediction": 0-100,
"readability": 0-100, "mobile_visibility": 0-100, "trending_fit": 0-100,
"reason": "one sentence"}}"""
        message = client.messages.create(
            model=CLAUDE_MODEL, max_tokens=400,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
                {"type": "text", "text": prompt},
            ]}],
        )
        try:
            from cost_tracker import log_usage
            log_usage("thumbnail_score", CLAUDE_MODEL,
                      message.usage.input_tokens, message.usage.output_tokens,
                      slug=slug, keyword=title)
        except Exception:
            pass
        raw = message.content[0].text.strip()
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        return _json.loads(m.group()) if m else {}
    except Exception as exc:
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        logger.warning(f"Thumbnail vision scoring failed for {image_path}: {exc}")
        return {}


def score_concepts(concepts: list[dict], title: str, slug: str = "") -> list[dict]:
    """Blend programmatic (40%) + LLM-vision (60%) scores into concept['score']."""
    for c in concepts:
        prog = _score_concept_programmatic(c["path"])
        llm = _score_concept_llm(c["path"], title, slug=slug)
        sub_scores = dict(prog)
        if llm:
            sub_scores.update({k: v for k, v in llm.items() if k != "reason"})
            llm_avg = sum(llm.get(k, 50) for k in
                          ("emotional_strength", "curiosity", "ctr_prediction",
                           "readability", "mobile_visibility", "trending_fit")) / 6
            prog_avg = (prog["contrast"] + prog["mobile_visibility"]) / 2
            c["score"] = round(prog_avg * 0.4 + llm_avg * 0.6, 1)
            c["reason"] = llm.get("reason", "")
        else:
            c["score"] = round((prog["contrast"] + prog["mobile_visibility"]) / 2, 1)
            c["reason"] = ""
        c["sub_scores"] = sub_scores
    return concepts


# ── Orchestration ────────────────────────────────────────────────────────────────

def run_thumbnail_engine(video_path: Path, title: str, slug: str,
                          work_dir: Path, output_path: Path,
                          n: int = N_CONCEPTS_DEFAULT) -> dict:
    """
    Full pipeline: render N concepts, score every one, persist to
    db.variants, copy the winner to output_path.
    Returns {"top": concept dict or None, "all_count": int}.
    """
    concepts = generate_concepts(video_path, title, work_dir, n=n)
    if not concepts:
        return {"top": None, "all_count": 0}

    concepts = score_concepts(concepts, title, slug=slug)
    concepts.sort(key=lambda c: c["score"], reverse=True)

    variant_items = [{
        "content": str(c["path"]), "category": c["style"],
        "score": c["score"], "sub_scores": c["sub_scores"],
    } for c in concepts]
    variant_ids = db.insert_variants_bulk(slug, "thumbnail", variant_items)

    # Automatic A/B testing — see ab_testing.py's module docstring for why.
    chosen_idx, is_experiment = 0, False
    try:
        import ab_testing as _ab
        chosen_idx, is_experiment = _ab.select_with_experiment(len(concepts))
    except Exception:
        pass
    if variant_ids:
        db.mark_variant_chosen(variant_ids[chosen_idx])
        if is_experiment:
            logger.info(f"Thumbnail AI: A/B experiment — shipping #{chosen_idx + 1} instead of #1")

    try:
        import memory as _mem
        for vid, c in zip(variant_ids, concepts):
            _mem.remember_variant(slug, "thumbnail", vid, f"{c['style']} — {c.get('reason', '')}")
    except Exception:
        pass

    best = concepts[chosen_idx]
    save_thumbnail_jpeg(Image.open(best["path"]), output_path)
    logger.info(
        "Thumbnail AI: selected '%s' (frame %d) — score %.1f — %d concepts scored",
        best["style"], best["frame_index"], best["score"], len(concepts),
    )
    return {"top": best, "all_count": len(concepts)}
