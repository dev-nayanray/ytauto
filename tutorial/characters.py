"""
Modern human-proportioned illustrated characters for Tutorial Studio role-play videos.

Produces clean, contemporary semi-realistic editorial/cel-shaded developer characters
(Mentor + Learner) with:
  - Smooth human head/jaw/neck/shoulder anatomy (2x supersampled + proper alpha-composited shading)
  - 6 expressive emotions (explaining, curious, confused, excited, thinking, happy)
  - 4 mouth visemes (closed, half, open, wide) driven by real speech audio energy
  - Natural, irregular eye blinks
  - Optional AI-generated portrait per character (needs an image API key and
    character_style == "ai_illustrated"); the drawn characters are used otherwise
  - RolePlayStage: both characters at the right edge of every slide, so code, steps,
    quiz and text stay readable on the left while the Mentor and Learner talk
"""
from __future__ import annotations

import io
import logging
import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

logger = logging.getLogger("tutorial.characters")

# Generated portraits are machine-specific runtime files, so they live in the ignored data/ folder.
DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "tutorial_characters"

EMOTIONS = ("explaining", "curious", "confused", "excited", "thinking", "happy", "neutral")
MOUTHS = ("closed", "half", "open", "wide")

# Modern editorial developer character palettes (realistic warm tones + studio rim lighting)
PROFILES: dict[str, dict] = {
    "mentor": {
        "skin": (222, 174, 140),
        "skin_shadow": (190, 138, 106),
        "skin_light": (242, 204, 174),
        "cheek": (222, 134, 126),
        "hair": (26, 28, 38),
        "hair_hi": (72, 82, 108),
        "outfit": (38, 52, 86),
        "outfit_dark": (24, 34, 58),
        "shirt": (238, 242, 248),
        "accent": (245, 158, 11),
        "glasses": False,
        "hair_style": "short_modern",
        "stubble": True,
        "lip": (178, 100, 100),
        "rim": (250, 178, 62),
        "card_bg_top": (32, 42, 68),
        "card_bg_bot": (18, 24, 42),
    },
    "learner": {
        "skin": (232, 188, 156),
        "skin_shadow": (198, 150, 118),
        "skin_light": (248, 214, 188),
        "cheek": (232, 142, 144),
        "hair": (40, 28, 38),
        "hair_hi": (102, 74, 96),
        "outfit": (34, 92, 118),
        "outfit_dark": (20, 58, 78),
        "shirt": (245, 247, 252),
        "accent": (56, 189, 248),
        "glasses": True,
        "hair_style": "layered_long",
        "stubble": False,
        "lip": (198, 106, 114),
        "rim": (72, 206, 255),
        "card_bg_top": (24, 52, 72),
        "card_bg_bot": (15, 26, 44),
    },
}


# ── proper RGBA alpha-compositing helpers ──────────────────────────────────────

def _over(base: Image.Image, fn, blur: float = 0.0) -> Image.Image:
    """Draw semi-transparent shapes on a clean RGBA layer and alpha-composite over *base*."""
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer, "RGBA")
    fn(d)
    if blur > 0:
        layer = layer.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(base, layer)


def _smooth_poly(pts: list[tuple[float, float]], iterations: int = 2) -> list[tuple[float, float]]:
    """Chaikin corner-cutting subdivision so polygonal silhouettes become silky smooth curves."""
    cur = list(pts)
    for _ in range(iterations):
        nxt: list[tuple[float, float]] = []
        n = len(cur)
        for i in range(n):
            p0 = cur[i]
            p1 = cur[(i + 1) % n]
            nxt.append((0.75 * p0[0] + 0.25 * p1[0], 0.75 * p0[1] + 0.25 * p1[1]))
            nxt.append((0.25 * p0[0] + 0.75 * p1[0], 0.25 * p0[1] + 0.75 * p1[1]))
        cur = nxt
    return cur


# ── supersampled modern human-proportioned illustrated bust ─────────────────────

def draw_character(role: str = "mentor", emotion: str = "explaining", mouth: str = "closed",
                   blink: bool = False, width: int = 440, height: int = 520,
                   facing: str = "right", speaking: bool = False) -> Image.Image:
    """
    Render a modern illustrated character bust with realistic human proportions on a transparent
    RGBA canvas (2x supersampled; the shading is soft and clipped to the shape it belongs to).
    """
    prof = PROFILES.get(role, PROFILES["mentor"])
    emo = emotion if emotion in EMOTIONS else "explaining"
    mth = mouth if mouth in MOUTHS else "closed"

    ss = 2
    W, H = width * ss, height * ss
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    # The head is sized from the height of the picture (and is taller than it is wide), so the
    # character looks the same in a wide video card and in a tall thumbnail card.
    hw = min(H / 4.67, W * 0.33)           # half the width of the head
    hh = hw * 1.14                         # half the height of the head
    cx = W * 0.50
    head_cy = hh * 1.34                    # the eyes are half-way down the head
    sh_y = head_cy + hh * 1.30             # the shoulders: a neck below the chin
    neck_w = hw * (0.42 if prof.get("stubble") else 0.35)

    skin = prof["skin"]
    skin_s = prof["skin_shadow"]
    skin_l = prof["skin_light"]
    hair = prof["hair"]
    hair_hi = prof["hair_hi"]
    outfit = prof["outfit"]
    outfit_d = prof["outfit_dark"]
    shirt = prof["shirt"]
    rim = prof["rim"]

    # 1. Back hair (for layered_long learner)
    if prof["hair_style"] == "layered_long":
        back_hair = _smooth_poly([
            (cx - hw * 1.20, head_cy - hh * 0.20),
            (cx - hw * 1.42, head_cy + hh * 0.95),
            (cx - hw * 1.22, head_cy + hh * 1.72),
            (cx - hw * 0.60, head_cy + hh * 1.60),
            (cx + hw * 0.60, head_cy + hh * 1.60),
            (cx + hw * 1.22, head_cy + hh * 1.72),
            (cx + hw * 1.42, head_cy + hh * 0.95),
            (cx + hw * 1.20, head_cy - hh * 0.20),
            (cx + hw * 0.98, head_cy - hh * 1.10),
            (cx, head_cy - hh * 1.22),
            (cx - hw * 0.98, head_cy - hh * 1.10),
        ])
        im = _over(im, lambda d: d.polygon(back_hair, fill=(*hair, 255)))

    # 2. Shoulders, torso & modern developer jacket
    torso = _smooth_poly([
        (cx - W * 0.48, H * 1.04),
        (cx - W * 0.43, sh_y + H * 0.08),
        (cx - W * 0.27, sh_y - H * 0.01),
        (cx - hw * 0.62, sh_y - H * 0.025),
        (cx + hw * 0.62, sh_y - H * 0.025),
        (cx + W * 0.27, sh_y - H * 0.01),
        (cx + W * 0.43, sh_y + H * 0.08),
        (cx + W * 0.48, H * 1.04),
    ])
    im = _over(im, lambda d: d.polygon(torso, fill=(*outfit, 255)))

    # The side away from the key light is a little darker.
    shade_side = _smooth_poly([
        (cx + hw * 0.10, sh_y - H * 0.02),
        (cx + W * 0.27, sh_y - H * 0.01),
        (cx + W * 0.43, sh_y + H * 0.08),
        (cx + W * 0.48, H * 1.04),
        (cx + hw * 0.12, H * 1.04),
    ])
    im = _over(im, lambda d: d.polygon(shade_side, fill=(*outfit_d, 120)))

    # Inner crew-neck tee + jacket edges
    v_neck = _smooth_poly([
        (cx - hw * 0.60, sh_y - H * 0.02),
        (cx + hw * 0.60, sh_y - H * 0.02),
        (cx + hw * 0.36, sh_y + H * 0.17),
        (cx, sh_y + H * 0.21),
        (cx - hw * 0.36, sh_y + H * 0.17),
    ])
    im = _over(im, lambda d: (
        d.polygon(v_neck, fill=(*shirt, 255)),
        d.line([(cx - hw * 0.66, sh_y - H * 0.01), (cx - hw * 0.34, sh_y + H * 0.20), (cx - hw * 0.30, H)],
               fill=(*outfit_d, 170), width=max(3, int(W * 0.008))),
        d.line([(cx + hw * 0.66, sh_y - H * 0.01), (cx + hw * 0.34, sh_y + H * 0.20), (cx + hw * 0.30, H)],
               fill=(*outfit_d, 170), width=max(3, int(W * 0.008))),
    ))

    # Rim light on the shoulder facing the key light (stronger while speaking)
    rim_alpha = 200 if speaking else 90
    im = _over(im, lambda d: d.line(
        [(cx - W * 0.455, H * 0.97), (cx - W * 0.425, sh_y + H * 0.085), (cx - W * 0.27, sh_y)],
        fill=(*rim, rim_alpha), width=max(4, int(W * 0.011)),
    ), blur=1.5)

    # 3. Neck + soft shadow the chin casts on it
    neck = _smooth_poly([
        (cx - neck_w, head_cy + hh * 0.74),
        (cx + neck_w, head_cy + hh * 0.74),
        (cx + neck_w * 1.18, sh_y + H * 0.04),
        (cx, sh_y + H * 0.10),
        (cx - neck_w * 1.18, sh_y + H * 0.04),
    ])
    im = _over(im, lambda d: d.polygon(neck, fill=(*skin, 255)))
    chin_sh = _smooth_poly([
        (cx - neck_w * 0.98, head_cy + hh * 0.80),
        (cx + neck_w * 0.98, head_cy + hh * 0.80),
        (cx + neck_w * 1.02, head_cy + hh * 1.12),
        (cx, head_cy + hh * 1.22),
        (cx - neck_w * 1.02, head_cy + hh * 1.12),
    ])
    im = _over(im, lambda d: d.polygon(chin_sh, fill=(*skin_s, 135)), blur=max(3.0, W * 0.014))

    # 4. Ears
    ear_rx, ear_ry = hw * 0.15, hh * 0.20

    def _draw_ears(d):
        for side in (-1, 1):
            ex = cx + side * hw * 0.95
            ey = head_cy + hh * 0.07
            ear_col = skin_s if side > 0 else skin
            d.ellipse((ex - ear_rx, ey - ear_ry, ex + ear_rx, ey + ear_ry), fill=(*ear_col, 255))
            d.arc((ex - ear_rx * 0.55, ey - ear_ry * 0.50, ex + ear_rx * 0.55, ey + ear_ry * 0.50),
                  200 if side < 0 else 20, 340 if side < 0 else 160,
                  fill=(*skin_s, 175), width=max(2, int(W * 0.005)))
    im = _over(im, _draw_ears)

    # 5. Head and jaw
    face_pts = _smooth_poly([
        (cx, head_cy - hh * 1.00),
        (cx + hw * 0.70, head_cy - hh * 0.90),
        (cx + hw * 0.98, head_cy - hh * 0.42),
        (cx + hw * 0.99, head_cy + hh * 0.10),
        (cx + hw * 0.84, head_cy + hh * 0.56),
        (cx + hw * 0.46, head_cy + hh * 0.88),
        (cx, head_cy + hh * 1.00),
        (cx - hw * 0.46, head_cy + hh * 0.88),
        (cx - hw * 0.84, head_cy + hh * 0.56),
        (cx - hw * 0.99, head_cy + hh * 0.10),
        (cx - hw * 0.98, head_cy - hh * 0.42),
        (cx - hw * 0.70, head_cy - hh * 0.90),
    ], iterations=3)
    face_mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(face_mask).polygon(face_pts, fill=255)
    im = _over(im, lambda d: d.polygon(face_pts, fill=(*skin, 255)))

    # Soft shading of the face. Every part is a blurred mask of one flat colour, clipped to the
    # face, so no edge of the shading can ever show.
    face_soft = face_mask.filter(ImageFilter.GaussianBlur(max(1.0, W * 0.006)))

    def tint(base: Image.Image, colour: tuple, mask: Image.Image, peak: int, blur: float) -> Image.Image:
        alpha = mask.point(lambda v: v * peak // 255).filter(ImageFilter.GaussianBlur(blur))
        layer = Image.new("RGBA", (W, H), (*colour, 0))
        layer.putalpha(ImageChops.multiply(alpha, face_soft))
        return Image.alpha_composite(base, layer)

    # the side away from the key light is darker: one smooth gradient across the head
    span = (int(hw * 2.6), int(hh * 2.6))
    shade = Image.linear_gradient("L").rotate(90, expand=True).resize(span, Image.BILINEAR)
    shade = shade.point(lambda v: int(255 * max(0.0, (v / 255 - 0.35) / 0.65) ** 1.3))
    side_mask = Image.new("L", (W, H), 0)
    side_mask.paste(shade, (int(cx - hw * 1.3), int(head_cy - hh * 1.3)))
    im = tint(im, skin_s, side_mask, 74, W * 0.02)

    key_light = Image.new("L", (W, H), 0)      # the key light on the forehead and cheek
    ImageDraw.Draw(key_light).ellipse((cx - hw * 0.82, head_cy - hh * 0.64, cx - hw * 0.02, head_cy + hh * 0.22),
                                      fill=255)
    im = tint(im, skin_l, key_light, 52, W * 0.035)

    cheeks = Image.new("L", (W, H), 0)
    cd = ImageDraw.Draw(cheeks)
    for sign in (-1, 1):
        bx, by = cx + sign * hw * 0.52, head_cy + hh * 0.27
        cd.ellipse((bx - hw * 0.26, by - hh * 0.10, bx + hw * 0.26, by + hh * 0.10), fill=255)
    im = tint(im, prof["cheek"], cheeks, 74 if emo in ("happy", "excited") else 48, W * 0.028)

    if prof.get("stubble"):                    # a groomed jaw: a soft shadow along the chin
        jaw = Image.new("L", (W, H), 0)
        ImageDraw.Draw(jaw).polygon(_smooth_poly([
            (cx - hw * 0.72, head_cy + hh * 0.50),
            (cx - hw * 0.44, head_cy + hh * 0.86),
            (cx, head_cy + hh * 0.99),
            (cx + hw * 0.44, head_cy + hh * 0.86),
            (cx + hw * 0.72, head_cy + hh * 0.50),
            (cx + hw * 0.38, head_cy + hh * 0.66),
            (cx, head_cy + hh * 0.72),
            (cx - hw * 0.38, head_cy + hh * 0.66),
        ]), fill=255)
        im = tint(im, (92, 68, 58), jaw, 36, W * 0.022)

    # 6. Eyes & natural blinking
    eye_y = head_cy - hh * 0.02
    eye_dx = hw * 0.40
    eye_rx = hw * 0.20
    iris_r = hw * 0.112                      # the lids cover the top of the iris, like a real eye
    eye_ry = iris_r * 1.14 * {"excited": 1.16, "curious": 1.08, "confused": 1.06}.get(emo, 1.0)
    if emo == "happy":                       # smiling eyes: the raised cheeks push the lower lid up
        eye_ry *= 0.64
    gaze_x = hw * 0.05 if emo == "thinking" else hw * 0.012
    gaze_y = -hh * 0.035 if emo == "thinking" else 0.0
    iris_col = (92, 60, 44) if role == "mentor" else (78, 52, 46)
    lid_w = max(4, int(W * 0.010))
    lash = prof["hair_style"] == "layered_long"

    # The iris is drawn on its own layer and clipped to the eye whites, so a narrowing eye
    # covers it instead of squeezing it.
    look = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    whites = Image.new("L", (W, H), 0)
    ld, wd = ImageDraw.Draw(look, "RGBA"), ImageDraw.Draw(whites)
    for side in (-1, 1):
        ex = cx + side * eye_dx
        wd.ellipse((ex - eye_rx, eye_y - eye_ry, ex + eye_rx, eye_y + eye_ry), fill=255)
        ix, iy = ex + gaze_x, eye_y + gaze_y
        ld.ellipse((ix - iris_r, iy - iris_r, ix + iris_r, iy + iris_r), fill=(*iris_col, 255))
        pr = iris_r * 0.52
        ld.ellipse((ix - pr, iy - pr, ix + pr, iy + pr), fill=(16, 14, 18, 255))
        hr = iris_r * 0.32
        ld.ellipse((ix - iris_r * 0.34 - hr, iy - iris_r * 0.36 - hr, ix - iris_r * 0.34 + hr, iy - iris_r * 0.36 + hr),
                   fill=(255, 255, 255, 255))
        hr2 = hr * 0.45
        ld.ellipse((ix + iris_r * 0.30 - hr2, iy + iris_r * 0.36 - hr2, ix + iris_r * 0.30 + hr2, iy + iris_r * 0.36 + hr2),
                   fill=(255, 255, 255, 210))
    look.putalpha(ImageChops.multiply(look.getchannel("A"), whites))
    im = _over(im, lambda d: [d.ellipse((cx + side * eye_dx - eye_rx, eye_y - eye_ry,
                                         cx + side * eye_dx + eye_rx, eye_y + eye_ry), fill=(250, 251, 254, 255))
                              for side in (-1, 1)])
    im = Image.alpha_composite(im, look)

    def _draw_eyes(d):
        for side in (-1, 1):
            ex = cx + side * eye_dx
            if blink:
                d.arc((ex - eye_rx * 1.04, eye_y - eye_ry * 0.6, ex + eye_rx * 1.04, eye_y + eye_ry * 1.6),
                      20, 160, fill=(32, 26, 28, 255), width=lid_w)
                continue
            d.arc((ex - eye_rx * 1.06, eye_y - eye_ry * 1.22, ex + eye_rx * 1.06, eye_y + eye_ry * 1.0),
                  188, 352, fill=(24, 20, 24, 255), width=lid_w)
            d.arc((ex - eye_rx * 0.88, eye_y - eye_ry * 0.30, ex + eye_rx * 0.88, eye_y + eye_ry * 1.30),
                  25, 155, fill=(*skin_s, 120), width=max(2, int(W * 0.005)))
            d.arc((ex - eye_rx * 0.92, eye_y - eye_ry * 1.80, ex + eye_rx * 0.92, eye_y + eye_ry * 0.55),
                  205, 335, fill=(*skin_s, 95), width=max(2, int(W * 0.004)))
            if lash:                           # a small outward flick at the outer corner
                d.line([(ex + side * eye_rx * 0.72, eye_y - eye_ry * 0.82), (ex + side * eye_rx * 1.26, eye_y - eye_ry * 1.22)],
                       fill=(24, 20, 24, 255), width=lid_w)
    im = _over(im, _draw_eyes)

    # 7. Eyebrows: (inner, arch, outer) heights in units of hh. A friendly relaxed arch is the base.
    brow_y = eye_y - hh * 0.20
    brow_w = max(5, int(W * 0.012))
    BROWS = {
        "neutral": (0.012, -0.018, 0.018),
        "explaining": (-0.004, -0.034, 0.010),
        "curious": (0.012, -0.018, 0.018),      # the right brow is raised separately
        "confused": (-0.050, -0.028, 0.050),    # inner ends up, outer ends down = puzzled
        "excited": (-0.050, -0.082, -0.028),
        "thinking": (0.012, -0.018, 0.018),     # the left brow is lowered separately
        "happy": (-0.020, -0.050, -0.012),
    }

    def _draw_brows(d):
        base = BROWS.get(emo, BROWS["neutral"])
        for side in (-1, 1):
            lift = 0.0
            if emo == "curious" and side == 1:
                lift = -hh * 0.075
            elif emo == "thinking" and side == -1:
                lift = hh * 0.034
            x_in, x_out = cx + side * (eye_dx - eye_rx * 1.08), cx + side * (eye_dx + eye_rx * 1.02)
            x_arch = x_in + (x_out - x_in) * 0.58
            d.line([(x_in, brow_y + base[0] * hh + lift), (x_arch, brow_y + base[1] * hh + lift),
                    (x_out, brow_y + base[2] * hh + lift)], fill=(*hair, 235), width=brow_w, joint="curve")
    im = _over(im, _draw_brows)

    # 8. Soft sculpted human nose
    nose_y = head_cy + hh * 0.22
    nose_w = max(3, int(W * 0.006))
    im = _over(im, lambda d: (
        d.line([(cx - hw * 0.03, eye_y + hh * 0.06), (cx - hw * 0.04, nose_y)],
               fill=(*skin_l, 150), width=nose_w),
        d.line([(cx + hw * 0.02, eye_y + hh * 0.08), (cx + hw * 0.07, nose_y), (cx - hw * 0.02, nose_y + hh * 0.045)],
               fill=(*skin_s, 190), width=nose_w),
    ))

    # 9. Expressive Mouth (synced to audio energy visemes!)
    my = head_cy + hh * 0.50
    mw = hw * 0.36
    lip = prof["lip"]
    mouth_dark = (74, 30, 38, 255)
    teeth = (250, 250, 254, 255)
    tongue = (202, 102, 112, 240)
    stroke = max(4, int(W * 0.009))

    def _open_mouth(d, half_w, top, bottom):
        """An open speaking mouth: flat top with the teeth showing, round bottom, tongue inside."""
        r = min(half_w * 0.55, (bottom - top) * 0.9)   # radius of the round bottom
        d.rectangle((cx - half_w, top, cx + half_w, bottom - r), fill=mouth_dark)
        d.pieslice((cx - half_w, bottom - 2 * r, cx + half_w, bottom), 0, 180, fill=mouth_dark)
        d.line([(cx - half_w, top), (cx - half_w, bottom - r)], fill=lip, width=stroke)
        d.line([(cx + half_w, top), (cx + half_w, bottom - r)], fill=lip, width=stroke)
        d.arc((cx - half_w, bottom - 2 * r, cx + half_w, bottom), 0, 180, fill=lip, width=stroke)
        d.line([(cx - half_w, top), (cx + half_w, top)], fill=lip, width=stroke)
        th = max(stroke * 1.3, (bottom - top) * 0.22)   # the strip of upper teeth
        d.rounded_rectangle((cx - half_w * 0.80, top + stroke * 0.5, cx + half_w * 0.80, top + stroke * 0.5 + th),
                            radius=max(1, int(th * 0.35)), fill=teeth)
        d.ellipse((cx - half_w * 0.55, bottom - r * 1.05, cx + half_w * 0.55, bottom - r * 0.05), fill=tongue)

    def _draw_mouth(d):
        if mth == "closed":
            smile = {"happy": 1.0, "excited": 1.08, "explaining": 0.72, "curious": 0.66, "neutral": 0.6}.get(emo)
            if smile is None:                  # puzzled or thinking: an uncertain, slightly crooked line
                d.line([(cx - mw * 0.55, my + hh * 0.012), (cx + mw * 0.55, my - hh * 0.012)], fill=lip, width=stroke)
            else:
                box = (cx - mw * smile, my - hh * 0.10, cx + mw * smile, my + hh * 0.10 + hh * 0.05 * smile)
                d.arc(box, 15, 165, fill=lip, width=stroke)
                # the light on the lower lip gives the mouth some volume
                d.arc((box[0] + stroke, box[1] + stroke * 1.7, box[2] - stroke, box[3] + stroke * 1.1),
                      40, 140, fill=(*skin_l, 150), width=max(2, stroke // 2))
        elif mth == "half":
            _open_mouth(d, mw * 0.46, my - hh * 0.030, my + hh * 0.160)
        elif mth == "open":
            _open_mouth(d, mw * 0.70, my - hh * 0.040, my + hh * 0.260)
        else:  # wide
            _open_mouth(d, mw * 0.98, my - hh * 0.035, my + hh * 0.205)
    im = _over(im, _draw_mouth)

    # 10. Modern thin-frame glasses (properly alpha-composited!)
    if prof.get("glasses"):
        gcol = (34, 46, 66, 235)
        gw = max(3, int(W * 0.007))
        grx, gry = eye_rx * 1.42, eye_rx * 0.80

        def _draw_glasses(d):
            for side in (-1, 1):
                gx = cx + side * eye_dx
                d.rounded_rectangle((gx - grx, eye_y - gry, gx + grx, eye_y + gry),
                                    radius=int(gry * 0.52), fill=(220, 240, 255, 28), outline=gcol, width=gw)
                d.line([(gx - grx * 0.52, eye_y - gry * 0.42), (gx - grx * 0.18, eye_y - gry * 0.70)],
                       fill=(255, 255, 255, 115), width=max(2, int(W * 0.005)))
            d.line([(cx - eye_dx + grx, eye_y - gry * 0.08), (cx + eye_dx - grx, eye_y - gry * 0.08)], fill=gcol, width=gw)
            # the arms of the glasses, towards the ears
            edge = hw * 0.97
            d.line([(cx - eye_dx - grx, eye_y - gry * 0.10), (cx - edge, eye_y - gry * 0.30)], fill=gcol, width=gw)
            d.line([(cx + eye_dx + grx, eye_y - gry * 0.10), (cx + edge, eye_y - gry * 0.30)], fill=gcol, width=gw)
        im = _over(im, _draw_glasses)

    # 11. Styled modern front hair
    if prof["hair_style"] == "short_modern":
        front_hair = _smooth_poly([
            (cx - hw * 1.03, head_cy - hh * 0.06),
            (cx - hw * 1.08, head_cy - hh * 0.65),
            (cx - hw * 0.78, head_cy - hh * 1.15),
            (cx - hw * 0.14, head_cy - hh * 1.28),
            (cx + hw * 0.60, head_cy - hh * 1.20),
            (cx + hw * 1.04, head_cy - hh * 0.80),
            (cx + hw * 1.04, head_cy - hh * 0.06),
            (cx + hw * 0.90, head_cy - hh * 0.34),
            (cx + hw * 0.76, head_cy - hh * 0.68),
            (cx + hw * 0.18, head_cy - hh * 0.64),
            (cx - hw * 0.45, head_cy - hh * 0.78),
            (cx - hw * 0.86, head_cy - hh * 0.48),
            (cx - hw * 0.92, head_cy - hh * 0.12),
        ])
        im = _over(im, lambda d: d.polygon(front_hair, fill=(*hair, 255)))
        im = _over(im, lambda d: d.arc(
            (cx - hw * 0.70, head_cy - hh * 1.16, cx + hw * 0.62, head_cy - hh * 0.45),
            208, 322, fill=(*hair_hi, 85), width=max(6, int(W * 0.018)),
        ), blur=1.5)
    else:
        front_hair = _smooth_poly([
            (cx - hw * 1.14, head_cy + hh * 0.16),
            (cx - hw * 1.16, head_cy - hh * 0.62),
            (cx - hw * 0.80, head_cy - hh * 1.16),
            (cx, head_cy - hh * 1.25),
            (cx + hw * 0.82, head_cy - hh * 1.16),
            (cx + hw * 1.16, head_cy - hh * 0.60),
            (cx + hw * 1.12, head_cy + hh * 0.18),
            (cx + hw * 0.94, head_cy - hh * 0.30),
            (cx + hw * 0.66, head_cy - hh * 0.66),
            (cx + hw * 0.08, head_cy - hh * 0.80),
            (cx - hw * 0.56, head_cy - hh * 0.56),
            (cx - hw * 0.92, head_cy - hh * 0.24),
        ])
        im = _over(im, lambda d: d.polygon(front_hair, fill=(*hair, 255)))
        im = _over(im, lambda d: d.arc(
            (cx - hw * 0.72, head_cy - hh * 1.12, cx + hw * 0.72, head_cy - hh * 0.42),
            212, 328, fill=(*hair_hi, 90), width=max(6, int(W * 0.018)),
        ), blur=1.5)

    if facing == "left":
        im = im.transpose(Image.FLIP_LEFT_RIGHT)

    return im.resize((width, height), Image.LANCZOS)


# ── optional AI-generated modern illustrated portrait cache ────────────────────

def _ai_portrait_path(role: str) -> Path:
    return DATA_DIR / f"{role}_portrait.png"


def get_ai_portrait(role: str, s=None) -> Path | None:
    """
    Optionally generate & permanently cache a modern semi-realistic illustrated
    developer portrait (Pixar/editorial studio look) when character_style=='ai_illustrated'
    and OPENAI_API_KEY / STABILITY_API_KEY is configured.
    """
    path = _ai_portrait_path(role)
    if path.exists() and path.stat().st_size > 10_000:
        return path
    if s is not None and getattr(s, "character_style", "modern_human") != "ai_illustrated":
        return None
    try:
        from meditation import images as med_img
        prov = med_img._ai_provider("auto")
        if not prov:
            return None
        if role == "mentor":
            prompt = (
                "Modern semi-realistic 2D editorial cartoon illustration portrait of a friendly young "
                "male software developer mentor in a sleek dark navy hoodie, warm studio rim lighting, "
                "realistic human proportions, clean cel-shaded art style like modern tech animation, "
                "dark studio background, chest-up facing slightly right, crisp lines, no text"
            )
        else:
            prompt = (
                "Modern semi-realistic 2D editorial cartoon illustration portrait of a curious young "
                "female beginner developer wearing stylish thin glasses and a modern teal jacket, "
                "warm studio rim lighting, realistic human proportions, clean cel-shaded art style "
                "like modern tech animation, dark studio background, chest-up facing slightly left, crisp lines, no text"
            )
        raw = med_img.generate_ai_image(prompt, prov)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.open(io.BytesIO(raw)).convert("RGBA").resize((640, 640), Image.LANCZOS).save(path, "PNG")
        return path
    except Exception as exc:
        logger.debug(f"AI portrait generation skipped for {role}: {exc}")
        return None


def _draw_character_card(base: Image.Image, role: str, name: str, role_label: str,
                         box: tuple[int, int, int, int], emotion: str, mouth: str,
                         blink: bool, speaking: bool, facing: str, accent: tuple[int, int, int],
                         theme, ai_portrait: Path | None = None, bob_px: int = 0) -> None:
    """Composite one character inside a sleek modern studio glass portrait card."""
    x0, y0, x1, y1 = box
    cw, ch = max(40, x1 - x0), max(40, y1 - y0)
    prof = PROFILES.get(role, PROFILES["mentor"])
    rim = accent if role == "mentor" else prof["rim"]
    radius = theme.px(24)

    # Outer speaking rim glow on base
    if speaking:
        glow = Image.new("RGBA", base.size, (0, 0, 0, 0))
        ImageDraw.Draw(glow, "RGBA").rounded_rectangle(
            (x0 - theme.px(6), y0 - theme.px(6), x1 + theme.px(6), y1 + theme.px(6)),
            radius=radius + theme.px(4), fill=(*rim, 90),
        )
        glow = glow.filter(ImageFilter.GaussianBlur(theme.px(16)))
        base.paste(glow, (0, 0), glow)

    # Build the card itself in RGBA so studio gradient + bokeh + character alpha-composite cleanly!
    grad = Image.linear_gradient("L").resize((cw, ch))
    card_rgb = Image.composite(
        Image.new("RGB", (cw, ch), prof["card_bg_bot"]),
        Image.new("RGB", (cw, ch), prof["card_bg_top"]),
        grad,
    )
    card = card_rgb.convert("RGBA")

    # Soft studio lighting bokeh inside the card
    card = _over(card, lambda d: (
        d.ellipse((cw * 0.04, ch * 0.02, cw * 0.58, ch * 0.42), fill=(*rim, 58 if speaking else 26)),
        d.ellipse((cw * 0.56, ch * 0.14, cw * 0.98, ch * 0.52), fill=(99, 102, 241, 42)),
    ), blur=max(8.0, cw * 0.06))

    # Character artwork (AI portrait or supersampled modern human-proportioned illustration)
    if ai_portrait and ai_portrait.exists():
        pic = Image.open(ai_portrait).convert("RGBA")
        scale = max(cw / pic.width, ch / pic.height)
        pic = pic.resize((int(pic.width * scale + 1), int(pic.height * scale + 1)), Image.LANCZOS)
        l, tp = (pic.width - cw) // 2, max(0, (pic.height - ch) // 3)
        pic = pic.crop((l, tp, l + cw, tp + ch))
        if not speaking:
            rgb_p = ImageEnhance.Brightness(pic.convert("RGB")).enhance(0.78)
            pic = Image.merge("RGBA", (*rgb_p.split(), pic.split()[3]))
        card = Image.alpha_composite(card, pic)
    else:
        char_img = draw_character(role=role, emotion=emotion, mouth=mouth, blink=blink,
                                  width=int(cw * 0.96), height=int(ch * 0.94),
                                  facing=facing, speaking=speaking)
        if not speaking:
            rgb_part = ImageEnhance.Brightness(char_img.convert("RGB")).enhance(0.80)
            char_img = Image.merge("RGBA", (*rgb_part.split(), char_img.split()[3]))
        char_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        px_c = (cw - char_img.width) // 2
        py_c = ch - char_img.height + bob_px
        char_layer.paste(char_img, (px_c, py_c), char_img)
        card = Image.alpha_composite(card, char_layer)

    # Sleek bottom name pill + live speaking waveform bars
    bar_h = theme.px(60)
    f_name = theme.font(24, "bold")
    f_role = theme.font(17, "semibold")

    def _draw_badge(d):
        d.rounded_rectangle((theme.px(10), ch - bar_h - theme.px(10),
                             cw - theme.px(10), ch - theme.px(10)),
                            radius=theme.px(14), fill=(10, 14, 26, 222),
                            outline=(*rim, 185 if speaking else 55), width=max(1, theme.px(2)))
        d.text((theme.px(22), ch - bar_h - theme.px(2)), name, font=f_name, fill=(246, 248, 252, 255))
        d.text((theme.px(22), ch - theme.px(32)), role_label, font=f_role, fill=(*rim, 240))
        if speaking:
            heights = {"closed": (6, 9, 6), "half": (10, 18, 12), "open": (14, 26, 16), "wide": (18, 32, 22)}[mouth]
            bx = cw - theme.px(50)
            by = ch - theme.px(22)
            for j, hh_v in enumerate(heights):
                bh = theme.px(hh_v)
                rx = bx + j * theme.px(10)
                d.rounded_rectangle((rx, by - bh, rx + theme.px(6), by), radius=theme.px(3), fill=(*rim, 255))

    card = _over(card, _draw_badge)

    # Rounded clip mask + crisp outer border
    mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, cw, ch), radius=radius, fill=255)
    base.paste(card.convert("RGB"), (x0, y0), mask)
    bd = ImageDraw.Draw(base, "RGBA")
    outline_col = (*rim, 240) if speaking else (255, 255, 255, 48)
    bd.rounded_rectangle((x0, y0, x1, y1), radius=radius, outline=outline_col, width=theme.px(4 if speaking else 2))


# ── the role-play stage ─────────────────────────────────────────────────────────

PANEL_SHARE = 0.26          # width of the character panel as a share of the frame width
ROLE_LABELS = {"en": {"mentor": "MENTOR", "learner": "LEARNER"},
               "bn": {"mentor": "মেন্টর", "learner": "শিক্ষার্থী"}}
# How a character looks while the other one is talking.
LISTENER_EMOTION = {
    "learner": {"intro": "curious", "concept": "curious", "code": "thinking", "steps": "thinking", "tip": "thinking",
                "practice": "happy", "quiz": "thinking", "recap": "happy", "outro": "happy"},
    "mentor": {"intro": "happy", "concept": "happy", "code": "thinking", "steps": "happy", "tip": "thinking",
               "practice": "happy", "quiz": "thinking", "recap": "happy", "outro": "happy"},
}
# The mood of the Mentor when a lesson has no dialogue and the narration is spoken as one turn.
MENTOR_MOOD = {"intro": "happy", "concept": "explaining", "code": "explaining", "steps": "explaining",
               "tip": "thinking", "practice": "happy", "quiz": "thinking", "recap": "happy", "outro": "happy"}


def listener_emotion(listener: str, kind: str, speaker_emotion: str) -> str:
    """The face of the character who is listening: attentive by default, pleased when the other is happy."""
    if speaker_emotion in ("excited", "happy"):
        return "happy"
    return LISTENER_EMOTION.get(listener, LISTENER_EMOTION["learner"]).get(kind, "curious")


def blink_frames(n: int, fps: int, seed: int = 0, length_s: float = 0.14) -> list[bool]:
    """Which animation frames a character blinks in: a short blink every 2-5 seconds, at natural irregular times."""
    rng = random.Random(seed)
    out = [False] * max(0, n)
    t, hold = rng.uniform(0.6, 2.5), max(1, int(round(length_s * fps)))
    while t * fps < n:
        first = int(t * fps)
        for k in range(hold):
            if first + k < n:
                out[first + k] = True
        t += rng.uniform(2.2, 5.2)
    return out


def _dim(img: Image.Image, factor: float = 0.80) -> Image.Image:
    """Darken the colours of an RGBA picture, keeping its transparency (a character who is only listening)."""
    alpha = img.getchannel("A")
    grey = ImageEnhance.Brightness(img.convert("RGB")).enhance(factor)
    return Image.merge("RGBA", (*grey.split(), alpha))


MAX_CARD_CACHE = 96           # finished character cards kept in memory


class RolePlayStage:
    """
    The two characters, stacked at the right edge of every slide (Mentor on top, Learner below).
    The slide content must end at theme.right, which this class sets.

    Every card state (character, emotion, mouth, blink, speaking) is drawn once and then reused,
    so composing a video frame is only two image pastes.
    """

    def __init__(self, theme, mentor_name: str, learner_name: str,
                 ai_mentor: Path | None = None, ai_learner: Path | None = None, panel_share: float = PANEL_SHARE):
        self.t = theme
        w, h, px = theme.w, theme.h, theme.px
        self.cw = int(w * panel_share)
        self.x0 = w - px(36) - self.cw
        gap, top_y = px(16), px(110)
        self.ch = max(80, (h - px(165) - top_y - gap) // 2)
        self.pos = {"mentor": (self.x0, top_y), "learner": (self.x0, top_y + self.ch + gap)}
        theme.right_reserve = w - (self.x0 - px(20))
        self.names = {"mentor": mentor_name, "learner": learner_name}
        self.labels = ROLE_LABELS.get(theme.lang if theme.lang in ROLE_LABELS else "en", ROLE_LABELS["en"])
        self.ai = {"mentor": ai_mentor, "learner": ai_learner}
        self._frames: dict = {}
        self._sprites: dict = {}
        self._cards: dict = {}
        self._glow: dict = {}
        mask = Image.new("L", (self.cw * 2, self.ch * 2), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, self.cw * 2, self.ch * 2), radius=px(48), fill=255)
        self._mask = mask.resize((self.cw, self.ch), Image.LANCZOS)

    def _frame(self, role: str, speaking: bool) -> Image.Image:
        """The studio card behind a character: gradient, soft lights and border."""
        key = (role, speaking)
        if key not in self._frames:
            from tutorial.slides import Theme
            prof = PROFILES[role]
            rim = self.t.accent if role == "mentor" else prof["rim"]
            W, H = self.cw * 2, self.ch * 2
            # drawn at double size and then shrunk, so corners and borders are smooth
            B = Theme(W, H, self.t.lang, "#%02x%02x%02x" % tuple(self.t.accent), self.t.brand)
            B.k = 2.0 * self.t.k                          # scale from the frame, not from the card width
            im = Image.composite(Image.new("RGB", (W, H), prof["card_bg_bot"]),
                                 Image.new("RGB", (W, H), prof["card_bg_top"]),
                                 Image.linear_gradient("L").resize((W, H))).convert("RGBA")
            im = _over(im, lambda d: (
                d.ellipse((W * 0.02, -H * 0.08, W * 0.60, H * 0.44), fill=(*rim, 62 if speaking else 28)),
                d.ellipse((W * 0.54, H * 0.12, W * 1.00, H * 0.54), fill=(99, 102, 241, 44)),
            ), blur=B.px(34))
            im = _over(im, lambda d: (
                d.rounded_rectangle((0, 0, W, H), radius=B.px(24),
                                    outline=(*rim, 240) if speaking else (255, 255, 255, 48),
                                    width=B.px(4 if speaking else 2)),
            ))
            self._frames[key] = im.resize((self.cw, self.ch), Image.LANCZOS)
        return self._frames[key]

    def _sprite(self, role: str, emotion: str, mouth: str, blink: bool, speaking: bool) -> Image.Image:
        """The character for one state, on a transparent card-sized canvas, clipped to the rounded card."""
        key = (role, emotion, mouth, blink, speaking)
        if key not in self._sprites:
            cw, ch = self.cw, self.ch
            canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            portrait = self.ai.get(role)
            if portrait and Path(portrait).exists():
                pic = Image.open(portrait).convert("RGBA")
                scale = max(cw / pic.width, ch / pic.height)
                pic = pic.resize((int(pic.width * scale + 1), int(pic.height * scale + 1)), Image.LANCZOS)
                left, top = (pic.width - cw) // 2, max(0, (pic.height - ch) // 3)
                pic = pic.crop((left, top, left + cw, top + ch))
                canvas = pic if speaking else _dim(pic)
            else:
                # a little larger than the card: the shoulders run past its edges, so the face is easy to read
                k = 1.12
                char = draw_character(role=role, emotion=emotion, mouth=mouth, blink=blink,
                                      width=max(20, int(cw * 0.96 * k)), height=max(20, int(ch * 0.94 * k)),
                                      facing="left", speaking=speaking)
                if not speaking:
                    char = _dim(char)
                canvas.paste(char, ((cw - char.width) // 2, int(ch * 0.05)), char)   # the head starts near the top
            r, g, b, a = canvas.split()
            canvas = Image.merge("RGBA", (r, g, b, ImageChops.multiply(a, self._mask)))
            self._sprites[key] = canvas
        return self._sprites[key]

    def _badge(self, role: str, speaking: bool, mouth: str):
        """Draw the name badge, and the small equalizer bars that show the character is talking."""
        rim = self.t.accent if role == "mentor" else PROFILES[role]["rim"]
        t, cw, ch = self.t, self.cw, self.ch
        bar_h, pad = t.px(60), t.px(10)
        f_name, f_role = t.font(24, "bold"), t.font(17, "semibold")
        name, label = self.names[role], self.labels[role]

        def draw(d: ImageDraw.ImageDraw) -> None:
            d.rounded_rectangle((pad, ch - bar_h - pad, cw - pad, ch - pad), radius=t.px(14), fill=(10, 14, 26, 222),
                                outline=(*rim, 185 if speaking else 55), width=max(1, t.px(2)))
            d.text((t.px(22), ch - bar_h - t.px(2)), name, font=f_name, fill=(246, 248, 252, 255))
            d.text((t.px(22), ch - t.px(32)), label, font=f_role, fill=(*rim, 240))
            if speaking:
                heights = {"closed": (6, 9, 6), "half": (10, 18, 12), "open": (14, 26, 16), "wide": (18, 32, 22)}[mouth]
                for j, hgt in enumerate(heights):
                    x = cw - t.px(50) + j * t.px(10)
                    d.rounded_rectangle((x, ch - t.px(22) - t.px(hgt), x + t.px(6), ch - t.px(22)),
                                        radius=t.px(3), fill=(*rim, 255))
        return draw

    def _card(self, role: str, emotion: str, mouth: str, blink: bool, speaking: bool) -> tuple[Image.Image, Image.Image]:
        """A finished character card as (colours, transparency mask), ready to be pasted onto a slide."""
        key = (role, emotion, mouth, blink, speaking)
        if key not in self._cards:
            card = self._frame(role, speaking).copy()
            card.alpha_composite(self._sprite(role, emotion, mouth, blink, speaking))
            card = _over(card, self._badge(role, speaking, mouth))
            self._sprites.pop(key, None)                  # the finished card is what gets reused
            self._cards[key] = (card.convert("RGB"), card.getchannel("A"))
            if len(self._cards) > MAX_CARD_CACHE:         # bound the memory of a long lesson
                for old in list(self._cards)[:len(self._cards) - MAX_CARD_CACHE]:
                    self._cards.pop(old, None)
        return self._cards[key]

    def _glow_for(self, role: str) -> tuple[int, int, Image.Image, Image.Image]:
        """A soft coloured light behind the character who is talking: (x, y, colours, transparency)."""
        pad = self.t.px(24)
        if role not in self._glow:
            rim = self.t.accent if role == "mentor" else PROFILES[role]["rim"]
            glow = Image.new("RGBA", (self.cw + 2 * pad, self.ch + 2 * pad), (0, 0, 0, 0))
            ImageDraw.Draw(glow, "RGBA").rounded_rectangle(
                (pad, pad, pad + self.cw, pad + self.ch), radius=self.t.px(26), fill=(*rim, 95))
            glow = glow.filter(ImageFilter.GaussianBlur(self.t.px(16)))
            self._glow[role] = (glow.convert("RGB"), glow.getchannel("A"))
        rgb, alpha = self._glow[role]
        x, y = self.pos[role]
        return x - pad, y - pad, rgb, alpha

    def frame(self, base: Image.Image, speaker: str | None, emotions: dict[str, str],
              mouths: dict[str, str], blinks: dict[str, bool]) -> Image.Image:
        """A finished slide: *base* with both characters on it. *speaker* is the character who is talking
        (None = nobody); the other one listens with a closed mouth."""
        out = base.copy()
        for role in ("mentor", "learner"):
            speaking = speaker == role
            if speaking:
                gx, gy, grgb, galpha = self._glow_for(role)
                out.paste(grgb, (gx, gy), galpha)
            rgb, alpha = self._card(role, emotions[role], mouths[role] if speaking else "closed",
                                    blinks[role], speaking)
            out.paste(rgb, self.pos[role], alpha)
        return out

    def preview(self, mentor_emotion: str = "explaining", learner_emotion: str = "curious") -> Image.Image:
        """Both characters side by side (Mentor talking, Learner listening) for the dashboard."""
        gap = self.t.px(24)
        out = Image.new("RGB", (self.cw * 2 + gap, self.ch), (13, 17, 30))
        for i, (role, emo, mouth, speaking) in enumerate((("mentor", mentor_emotion, "half", True),
                                                          ("learner", learner_emotion, "closed", False))):
            rgb, alpha = self._card(role, emo, mouth, False, speaking)
            out.paste(rgb, (i * (self.cw + gap), 0), alpha)
        return out


def render_roleplay_thumbnail(lesson: dict, theme, dest: Path,
                              mentor_name: str = "Rafi", learner_name: str = "Maya",
                              ai_mentor: Path | None = None, ai_learner: Path | None = None) -> Path:
    """High-CTR 1280x720 thumbnail featuring the modern illustrated Mentor & Learner pair."""
    from thumb import save_thumbnail_jpeg
    from tutorial.slides import Theme, _background, _wrap

    T = Theme(1280, 720, theme.lang, "#%02x%02x%02x" % theme.accent, theme.brand)
    img = _background(T)

    # Right half (in 1920x1080 virtual coordinates, scaled automatically by T.px()):
    labels = ROLE_LABELS.get(theme.lang if theme.lang in ROLE_LABELS else "en", ROLE_LABELS["en"])
    _draw_character_card(
        img, "mentor", mentor_name, labels["mentor"],
        (T.px(1010), T.px(110), T.px(1430), T.px(960)),
        "explaining", "half", False, True, "left", T.accent, T, ai_mentor,
    )
    _draw_character_card(
        img, "learner", learner_name, labels["learner"],
        (T.px(1460), T.px(160), T.px(1860), T.px(960)),
        "curious", "closed", False, False, "left", T.accent, T, ai_learner,
    )

    d = ImageDraw.Draw(img, "RGBA")
    badge = (lesson.get("thumbnail_badge") or "ROLE-PLAY LESSON").upper()
    f_b = T.font(40, "bold")
    bw = d.textlength(badge, font=f_b)
    d.rounded_rectangle((T.px(60), T.px(75), T.px(60) + bw + T.px(52), T.px(75) + T.px(74)),
                        radius=T.px(18), fill=(*T.accent, 255))
    d.text((T.px(86), T.px(112)), badge, font=f_b, fill=(15, 15, 20), anchor="lm")

    words = (lesson.get("thumbnail_text") or lesson.get("title") or "").upper().split()
    max_w = T.px(890)
    size = 152
    lines = [" ".join(words)]
    f = T.font(size, "bold")
    while size > 70:
        f = T.font(size, "bold")
        lines = _wrap(d, " ".join(words), f, max_w, 3)
        if len(lines) <= 3 and all(d.textlength(ln, font=f) <= max_w for ln in lines):
            break
        size -= 8
    y = T.px(210)
    for i, ln in enumerate(lines):
        col = (*T.accent, 255) if i == len(lines) - 1 and len(lines) > 1 else (255, 255, 255, 255)
        d.text((T.px(60) + T.px(5), y + T.px(6)), ln, font=f, fill=(0, 0, 0, 175))
        d.text((T.px(60), y), ln, font=f, fill=col)
        y += int(f.size * 1.06)
    if lesson.get("thumbnail_sub"):
        sub_lines = _wrap(d, lesson["thumbnail_sub"], T.font(44, "semibold"), max_w, 2)
        sy = y + T.px(26)
        for sl in sub_lines:
            d.text((T.px(64), sy), sl, font=T.font(44, "semibold"), fill=(230, 234, 242))
            sy += T.px(54)

    dest.parent.mkdir(parents=True, exist_ok=True)
    save_thumbnail_jpeg(img, dest)
    return dest
