"""
Animated meditation scenes painted entirely in code. They need no stock
footage, no API keys and no copyrighted material.

Every scene is a *seamless loop*: all motion (twinkling stars, water ripples,
drifting clouds/fog, aurora waves, light rays, floating particles) is periodic
over the scene's period T, so the clip can repeat forever without a visible jump.

    python -m meditation.scenes lotus_pond emerald preview.png   # one still frame

Scenes (each with 3 colour variants, see VARIANTS): moonlit_lake, aurora,
sunset_ocean, misty_forest, cosmic, rain_window, candle_glow, lotus_pond.
The script stage (meditation/director.py) lets Claude choose them per video.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter

from config import FFMPEG_EXE

W, H, FPS = 1920, 1080, 24
LW, LH = W // 4, H // 4                 # low-res grid for soft animated fields
TAU = np.float32(2 * np.pi)
YY, XX = np.mgrid[0:H, 0:W].astype(np.float32)


# ── building blocks ────────────────────────────────────────────────────────────

def rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)], dtype=np.float32)


def vgrad(stops: list[tuple[float, str]], h: int = H) -> np.ndarray:
    """Vertical gradient (h, 1, 3) from (position 0..1, colour) stops."""
    ys = np.linspace(0, 1, h)
    pos = [p for p, _ in stops]
    cols = np.stack([rgb(c) for _, c in stops])
    return np.stack([np.interp(ys, pos, cols[:, i]) for i in range(3)], -1)[:, None, :].astype(np.float32)


def noise2d(h: int, w: int, beta: float, rng) -> np.ndarray:
    """Tileable fractal noise in 0..1 (wraps in both directions)."""
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.rfftfreq(w)[None, :]
    f = np.sqrt(fx ** 2 + fy ** 2)
    f[0, 0] = 1
    spec = f ** (-beta) * np.exp(1j * rng.uniform(0, 2 * np.pi, f.shape))
    spec[0, 0] = 0
    n = np.fft.irfft2(spec, s=(h, w)).astype(np.float32)
    n -= n.min()
    return n / n.max()


def noise1d(n: int, beta: float, rng) -> np.ndarray:
    """Tileable 1-D fractal noise in -1..1."""
    f = np.fft.rfftfreq(n)
    f[0] = 1
    spec = f ** (-beta) * np.exp(1j * rng.uniform(0, 2 * np.pi, f.shape))
    spec[0] = 0
    x = np.fft.irfft(spec, n).astype(np.float32)
    return x / np.abs(x).max()


def ridge(rng, base: float, amp: float, beta: float = 1.8,
          trees: int = 0, tree_h: float = 0.0) -> np.ndarray:
    """Skyline y-coordinate per column: fractal hills, optionally with pine trees."""
    p = base - amp * noise1d(W, beta, rng)
    ground = p.copy()
    xs = np.arange(W)
    for _ in range(trees):
        cx = rng.uniform(0, W)
        hgt = tree_h * rng.uniform(0.5, 1.0)
        half = hgt * rng.uniform(0.24, 0.32)
        d = np.abs(xs - cx)
        m = d < half
        u = d[m] / half
        tiers = 0.06 * np.abs(np.sin(u * np.pi * 3.5))      # soft branch layers
        p[m] = np.minimum(p[m], ground[int(cx) % W] - hgt * (1 - u ** 0.8 - tiers).clip(0))
    return p.astype(np.float32)


def ridge_alpha(p: np.ndarray, bottom: int = H) -> np.ndarray:
    a = np.clip(YY - p[None, :] + 0.5, 0, 1)
    a[bottom:] = 0
    return a[..., None]


def radial(cx: float, cy: float, r: float) -> np.ndarray:
    return np.exp(-(((XX - cx) ** 2 + (YY - cy) ** 2) / (r * r)))[..., None]


def up(a: np.ndarray, h: int, w: int = W) -> np.ndarray:
    """Bilinear upscale of a low-res float field."""
    return np.asarray(Image.fromarray(a.astype(np.float32)).resize((w, h), Image.BILINEAR))


def drift(tex: np.ndarray, s: float, out_w: int = LW) -> np.ndarray:
    """Sample a horizontally-tileable texture shifted by s pixels (wraps, sub-pixel)."""
    tw = tex.shape[1]
    x = np.arange(out_w, dtype=np.float32) + s
    i0 = np.floor(x).astype(np.int64)
    f = (x - i0)[None, :]
    i0 %= tw
    return tex[:, i0] * (1 - f) + tex[:, (i0 + 1) % tw] * f


def blend(img: np.ndarray, color, a: np.ndarray) -> np.ndarray:
    return img * (1 - a) + color * a


class Stars:
    """Star field split into groups that twinkle with different periodic rhythms."""

    def __init__(self, rng, n: int, h: int, mask: np.ndarray | None = None, groups: int = 6):
        self.layers, self.params = [], []
        fade = np.linspace(1.0, 0.25, h, dtype=np.float32)[:, None]
        for _ in range(groups):
            L = np.zeros((h, W), np.float32)
            m = n // groups
            ys = (rng.random(m) ** 1.4 * h).astype(int)       # denser near the top
            xs = rng.integers(0, W, m)
            b = np.clip(rng.pareto(2.2, m) * 0.5 + 0.25, 0, 3)
            np.add.at(L, (ys, xs), b)
            L = gaussian_filter(L, 0.6) * 3.2 + gaussian_filter(L, 2.5) * 0.9
            L *= fade
            if mask is not None:
                L *= mask[:h]
            self.layers.append(L)
            self.params.append((int(rng.integers(2, 7)), rng.uniform(0, 2 * np.pi)))

    def at(self, ph: float) -> np.ndarray:
        out = np.zeros_like(self.layers[0])
        for L, (k, p) in zip(self.layers, self.params):
            out += L * (0.6 + 0.4 * np.sin(k * ph + p))
        return out[..., None]


class Particles:
    """Soft glowing motes on closed periodic paths (fireflies, dust, sparkles)."""

    def __init__(self, rng, n: int, x0, x1, y0, y1, radius: int, color: str, strength: float):
        self.x = rng.uniform(x0, x1, n)
        self.y = rng.uniform(y0, y1, n)
        self.ax, self.ay = rng.uniform(20, 120, n), rng.uniform(10, 60, n)
        self.kx, self.ky = rng.integers(1, 3, n), rng.integers(1, 3, n)
        self.px, self.py, self.pb = (rng.uniform(0, 2 * np.pi, n) for _ in range(3))
        self.kb = rng.integers(2, 6, n)
        r = radius
        g = np.mgrid[-r:r + 1, -r:r + 1].astype(np.float32)
        self.sprite = (np.exp(-(g[0] ** 2 + g[1] ** 2) / (r * r / 4)))[..., None] * rgb(color) * strength
        self.r = r

    def draw(self, img: np.ndarray, ph: float) -> None:
        r = self.r
        for i in range(len(self.x)):
            cx = int(self.x[i] + self.ax[i] * np.sin(self.kx[i] * ph + self.px[i]))
            cy = int(self.y[i] + self.ay[i] * np.sin(self.ky[i] * ph + self.py[i]))
            b = (0.5 + 0.5 * np.sin(self.kb[i] * ph + self.pb[i])) ** 2
            y0, y1, x0, x1 = cy - r, cy + r + 1, cx - r, cx + r + 1
            if y0 < 0 or x0 < 0 or y1 > H or x1 > W:
                continue
            img[y0:y1, x0:x1] += self.sprite * b


def reflect(img: np.ndarray, y0: int, ph: float, water: str, dark: float = 0.55) -> None:
    """Mirror everything above the horizon into the water with moving ripples (in place)."""
    hr = H - y0
    src = img[y0 - hr:y0][::-1]
    j = np.arange(hr, dtype=np.float32)[:, None]
    x = np.arange(W, dtype=np.float32)[None, :]
    depth = j / hr
    amp = 1.0 + 14.0 * depth
    dx = amp * (0.7 * np.sin(j * (0.55 - 0.35 * depth) + 12 * ph)
                + 0.3 * np.sin(x * 0.006 + j * 0.13 - 6 * ph))
    xi = np.clip((x + dx).astype(np.int32), 0, W - 1)
    out = src[np.arange(hr)[:, None], xi]
    fade = (dark * (1 - 0.35 * depth))[..., None]
    img[y0:] = out * fade + rgb(water) * (1 - fade) * 0.6


class Rising:
    """Soft motes that drift upward and wrap around (periodic over the scene)."""

    def __init__(self, rng, n: int, x0, x1, y_top, y_bottom, radius: int, color: str, strength: float):
        self.x = rng.uniform(x0, x1, n)
        self.y_top, self.span = y_top, y_bottom - y_top
        self.off = rng.uniform(0, 1, n)
        self.k = rng.integers(1, 3, n)
        self.sway, self.sk = rng.uniform(8, 40, n), rng.integers(1, 4, n)
        self.pb, self.kb = rng.uniform(0, 2 * np.pi, n), rng.integers(2, 6, n)
        r = radius
        g = np.mgrid[-r:r + 1, -r:r + 1].astype(np.float32)
        self.sprite = (np.exp(-(g[0] ** 2 + g[1] ** 2) / (r * r / 4)))[..., None] * rgb(color) * strength
        self.r = r

    def draw(self, img: np.ndarray, ph: float) -> None:
        r = self.r
        frac = ph / (2 * np.pi)
        for i in range(len(self.x)):
            u = (self.off[i] + self.k[i] * frac) % 1.0
            cy = int(self.y_top + self.span * (1 - u))
            cx = int(self.x[i] + self.sway[i] * np.sin(self.sk[i] * ph + self.pb[i]))
            fade = np.sin(np.pi * u)                       # fade in at the bottom, out at the top
            b = fade * (0.6 + 0.4 * np.sin(self.kb[i] * ph + self.pb[i]))
            y0, y1, x0, x1 = cy - r, cy + r + 1, cx - r, cx + r + 1
            if y0 < 0 or x0 < 0 or y1 > H or x1 > W:
                continue
            img[y0:y1, x0:x1] += self.sprite * b


# ── scenes ─────────────────────────────────────────────────────────────────────
# Each scene is fn(rng, P) -> (frame_fn(ph) -> float32 HxWx3, period_s), where P
# is one of the scene's colour variants. ph runs 0 → 2π over the period and every
# animation uses whole multiples of ph, so the clip loops without a seam.

def scene_moonlit_lake(rng, P):
    y0 = int(H * 0.64)
    s = P["sky"]
    base = np.broadcast_to(vgrad([(0, s[0]), (0.4, s[1]), (0.64, s[2]), (1, s[2])]), (H, W, 3)).copy()
    cx, cy, r = W * rng.uniform(0.25, 0.78), H * rng.uniform(0.16, 0.26), 44
    glow = radial(cx, cy, 380)
    base += glow * rgb(P["glow"]) * 0.55 + radial(cx, cy, 110) * rgb(P["halo"]) * 0.35
    d = np.sqrt((XX - cx) ** 2 + (YY - cy) ** 2)
    moon = np.clip(r - d, 0, 1)[..., None]
    tex = (0.88 + 0.12 * gaussian_filter(rng.random((H, W)).astype(np.float32), 6) * 3)[..., None]
    base = blend(base, rgb(P["moon"]) * tex, moon)
    alphas = []
    for (b, amp), col in zip([(y0 - 120, 150), (y0 - 60, 120), (y0 - 12, 55)], P["mountains"]):
        a = ridge_alpha(ridge(rng, b, amp), y0)
        base = blend(base, rgb(col), a)
        alphas.append(a)
    sky_mask = (1 - np.maximum.reduce(alphas))[..., 0] * (1 - moon[..., 0])
    stars = Stars(rng, 2600, y0, sky_mask)
    glit_a = noise2d(H - y0, W, 0.35, rng)
    glit_b = noise2d(H - y0, W, 0.35, rng)
    j = np.arange(H - y0, dtype=np.float32)[:, None]
    column = np.exp(-(((np.arange(W) - cx)[None, :]) / (25 + 260 * j / (H - y0))) ** 2)
    sparks = Particles(rng, 26, 0, W, y0 + 20, H - 30, 9, P["spark"], 0.5)

    def frame(ph):
        img = base.copy()
        img[:y0] += stars.at(ph) * rgb(P["star"])
        img += glow * rgb(P["glow"]) * 0.12 * (0.5 - 0.5 * np.cos(6 * ph))     # 10 s "breath"
        reflect(img, y0, ph, P["water"])
        shift = int((H - y0) * ph / (2 * np.pi)) % (H - y0)
        g = np.roll(glit_a, shift, 0) * np.roll(glit_b, -shift, 1)
        img[y0:] += (np.clip((g - 0.42) * 9, 0, 1) * column)[..., None] * rgb(P["glitter"]) * 0.9
        sparks.draw(img, ph)
        return img
    return frame, 60


def scene_aurora(rng, P):
    y0 = int(H * 0.66)
    s = P["sky"]
    base = np.broadcast_to(vgrad([(0, s[0]), (0.45, s[1]), (0.66, s[2]), (1, s[2])]), (H, W, 3)).copy()
    alphas = []
    for b, amp in [(y0 - 190, 95), (y0 - 85, 55), (y0 - 25, 22)]:
        alphas.append(ridge_alpha(ridge(rng, b, amp, 2.0), y0))
    sky_mask = (1 - np.maximum.reduce(alphas))[..., 0]
    stars = Stars(rng, 3200, y0, sky_mask)
    ha = y0 // 4
    yy = np.arange(ha, dtype=np.float32)[:, None]
    xx = np.arange(LW, dtype=np.float32)[None, :]
    rays = [noise1d(LW, 0.9, rng) for _ in range(2)]
    curtains = [(0.42, 0.13, 1, rng.uniform(0, 6)), (0.30, 0.09, 2, rng.uniform(0, 6))]

    def aurora(ph):
        g = np.zeros((ha, LW), np.float32)
        p = np.zeros((ha, LW), np.float32)
        for (cyf, wob, k, off), ray in zip(curtains, rays):
            yc = ha * (cyf + wob * np.sin(TAU * xx / LW * 1 + k * ph + off)
                       + 0.06 * np.sin(TAU * xx / LW * 3 - 2 * ph + off)
                       + 0.03 * np.sin(TAU * xx / LW * 7 + 3 * ph))
            dist = yy - yc
            up_ = np.exp(-(np.minimum(dist, 0) / (ha * 0.32)) ** 2)
            lo = np.exp(-(np.maximum(dist, 0) / (ha * 0.035)) ** 2)
            shift = 25 * np.sin(ph + off)
            rr = np.interp((np.arange(LW) + shift) % LW, np.arange(LW), ray)[None, :]
            inten = up_ * lo * (0.45 + 0.75 * np.clip(rr * 0.5 + 0.5, 0, 1) ** 2)
            inten *= 0.6 + 0.4 * np.sin(TAU * xx / LW * 2 + 2 * ph + off)
            top = np.clip(-dist / (ha * 0.45), 0, 1)
            g += inten * (1 - top)
            p += inten * top
        return up(g, y0), up(p, y0)

    stat = base.copy()
    for a, col in zip(alphas, P["mountains"]):
        stat = blend(stat, rgb(col), a)

    def frame(ph):
        img = stat.copy()
        g, p = aurora(ph)
        light = (g[..., None] * rgb(P["low"]) * 0.85 + p[..., None] * rgb(P["high"]) * 0.6)
        img[:y0] += (light + stars.at(ph) * rgb("#e6f0ff")) * sky_mask[:y0, :, None]
        img[:y0] += light * alphas[0][:y0] * (1 - alphas[1][:y0]) * 0.12
        reflect(img, y0, ph, P["water"], dark=0.6)
        return img
    return frame, 60


def scene_sunset_ocean(rng, P):
    y0 = int(H * 0.6)
    s = P["sky"]
    base = np.broadcast_to(vgrad([(0, s[0]), (0.25, s[1]), (0.45, s[2]), (0.56, s[3]), (0.6, s[4]),
                                  (1, s[4])]), (H, W, 3)).copy()
    cx, cy = W * rng.uniform(0.35, 0.65), y0 - 40
    glow = radial(cx, cy, 520)
    base += glow * rgb(P["glow"]) * 0.45 + radial(cx, cy, 150) * rgb(P["core"]) * 0.5
    d = np.sqrt((XX - cx) ** 2 + (YY - cy) ** 2)
    base = blend(base, rgb(P["sun"]) * 1.8, np.clip(72 - d, 0, 1)[..., None])
    base[y0 - 2:y0] = base[y0 - 3]
    hc = y0 // 4
    tex = noise2d(hc, 320, 2.3, rng)
    band = np.exp(-((np.arange(hc) / hc - 0.38) / 0.2) ** 2).astype(np.float32)[:, None]
    ccol = vgrad([(0, P["cloud"][0]), (0.55, P["cloud"][1]), (1, P["cloud"][2])], y0)
    j = np.arange(H - y0, dtype=np.float32)[:, None]
    column = np.exp(-(((np.arange(W) - cx)[None, :]) / (40 + 420 * j / (H - y0))) ** 2)
    glit_a = noise2d(H - y0, W, 0.3, rng)
    glit_b = noise2d(H - y0, W, 0.3, rng)

    def frame(ph):
        img = base.copy()
        dens = drift(tex, 320 * ph / (2 * np.pi)) * band
        dens = up(np.clip((dens - 0.33) * 2.6, 0, 1), y0)[..., None]
        img[:y0] = blend(img[:y0], ccol, dens * 0.9)
        img += glow * rgb(P["glow"]) * 0.08 * (0.5 - 0.5 * np.cos(6 * ph))
        reflect(img, y0, ph, P["water"], dark=0.7)
        img[y0:] *= rgb(P["tint"])
        shift = int((H - y0) * ph / (2 * np.pi)) % (H - y0)
        g = np.roll(glit_a, shift, 0) * np.roll(glit_b, -2 * shift, 1)
        img[y0:] += (np.clip((g - 0.38) * 7, 0, 1) * column)[..., None] * rgb(P["glitter"])
        return img
    return frame, 60


def scene_misty_forest(rng, P):
    s = P["sky"]
    base = np.broadcast_to(vgrad([(0, s[0]), (0.35, s[1]), (0.55, s[2]), (1, s[2])]), (H, W, 3)).copy()
    cx, cy = W * rng.uniform(0.2, 0.8), H * 0.26
    base += radial(cx, cy, 380) * rgb(P["sun_glow"]) * 0.32 + radial(cx, cy, 70) * rgb(P["sun_core"]) * 0.45
    ang = np.arctan2(YY - cy, XX - cx)
    idx = ((ang + np.pi) / (2 * np.pi) * 2048).astype(np.int32) % 2048
    fall = np.exp(-np.sqrt((XX - cx) ** 2 + (YY - cy) ** 2) / 900) * (YY > cy - 50)
    ray_a = (np.clip(noise1d(2048, 0.8, rng), 0, 1)[idx] * fall)[..., None]
    ray_b = (np.clip(noise1d(2048, 0.8, rng), 0, 1)[idx] * fall)[..., None]
    layers = []
    specs = [(0.50, 40, 70, 90), (0.60, 35, 60, 130), (0.72, 30, 45, 170), (0.85, 25, 35, 220), (0.99, 20, 22, 300)]
    for i, ((by, amp, trees, th), col) in enumerate(zip(specs, P["trees"])):
        p = ridge(rng, H * by, amp, 1.6, trees, th)
        a = ridge_alpha(p)
        top = int(max(0, p.min() - 2))
        fog = noise2d(LH, 240 if i % 2 else 320, 2.0, rng)
        fy = np.exp(-((np.arange(H) - H * by + 30) / 90) ** 2).astype(np.float32)[:, None]
        layers.append((a[top:], top, rgb(col), fog, fy, 1 if i % 2 else -1))
    dust = Particles(rng, 55, 0, W, H * 0.2, H * 0.85, 7, P["dust"], 0.35)

    def frame(ph):
        img = base.copy()
        w = 0.5 - 0.5 * np.cos(ph)
        img += (ray_a * (1 - w) + ray_b * w) * rgb(P["rays"]) * (0.22 + 0.06 * np.sin(6 * ph))
        for a, top, col, fog, fy, direction in layers:
            img[top:] = blend(img[top:], col, a)
            tw = fog.shape[1]
            f = up(drift(fog, direction * tw * ph / (2 * np.pi)), H)
            fa = (np.clip((f - 0.3) * 1.6, 0, 1) * fy * 0.55)[..., None]
            img[:] = blend(img, rgb(P["fog"]), fa)
        dust.draw(img, ph)
        return img
    return frame, 60


def scene_cosmic(rng, P):
    s = P["bg"]
    base = np.broadcast_to(vgrad([(0, s[0]), (0.5, s[1]), (1, s[2])]), (H, W, 3)).copy()
    t1, t2 = noise2d(LH, 400, 2.4, rng), noise2d(LH, 300, 2.2, rng)
    stars = Stars(rng, 5200, H)
    core = radial(W * 0.5, H * 0.5, 520)
    tilt = rng.uniform(-0.5, 0.5)
    band = (np.exp(-((YY - (H * 0.55 - (XX - W / 2) * tilt)) / 260) ** 2))[..., None]

    def frame(ph):
        img = base.copy()
        n1 = up(drift(t1, 400 * ph / (2 * np.pi)), H)[..., None]
        n2 = up(drift(t2, -300 * ph / (2 * np.pi)), H)[..., None]
        neb = (np.clip(n1 - 0.35, 0, 1) ** 1.6 * rgb(P["neb1"]) * 1.6
               + np.clip(n2 - 0.35, 0, 1) ** 1.6 * rgb(P["neb2"]) * 1.5) * band
        img += neb + core * rgb(P["core"]) * (0.10 + 0.06 * (0.5 - 0.5 * np.cos(6 * ph)))
        img += stars.at(ph) * rgb("#eef0ff")
        return img
    return frame, 60


def scene_rain_window(rng, P):
    """Rain on a window at night: blurred lights behind wet glass, drops sliding down."""
    base = np.broadcast_to(vgrad([(0, P["bg"][0]), (1, P["bg"][1])]), (H, W, 3)).copy()
    gy, gx = np.mgrid[0:LH, 0:LW].astype(np.float32)
    groups = []
    for _ in range(3):                                    # bokeh lights in 3 pulsing groups
        canvas = np.zeros((LH, LW, 3), np.float32)
        for _ in range(24):
            cx, cy = rng.uniform(0, LW), rng.uniform(LH * 0.1, LH * 0.95)
            rad = rng.uniform(4, 15)
            d = np.sqrt((gx - cx) ** 2 + (gy - cy) ** 2)
            disc = np.clip(rad - d, 0, 1.5) / 1.5 * rng.uniform(0.2, 0.6)
            canvas += disc[..., None] * rgb(P["bokeh"][int(rng.integers(0, len(P["bokeh"])))])
        big = np.stack([gaussian_filter(up(canvas[..., c], H), 4) for c in range(3)], -1)
        groups.append((big, int(rng.integers(1, 4)), rng.uniform(0, 2 * np.pi)))
    pts = np.zeros((H, W), np.float32)                    # static droplets on the glass
    m = 2400
    np.add.at(pts, (rng.integers(0, H, m), rng.integers(0, W, m)), rng.uniform(0.4, 1.0, m))
    drops = (gaussian_filter(pts, 1.4) * 1.6 - gaussian_filter(np.roll(pts, (3, 3), (0, 1)), 2.2) * 0.9)[..., None]
    tint = rgb(P["drop"])
    streaks = [(rng.uniform(20, W - 20), rng.uniform(80, 260), int(rng.integers(1, 4)), rng.uniform(0, 1))
               for _ in range(24)]
    prof = np.linspace(0, 1, 256, dtype=np.float32) ** 1.5

    def frame(ph):
        img = base.copy()
        for big, k, p in groups:
            img += big * (0.75 + 0.25 * np.sin(k * ph + p))
        img += drops * tint * 3.5
        frac = ph / (2 * np.pi)
        for x, ln, k, off in streaks:
            head = ((off + k * frac) % 1.0) * (H + ln)
            y1, ys = int(min(H, head)), int(max(0, head - ln))
            if y1 - ys < 4:
                continue
            t = prof[np.linspace(0, 255, y1 - ys).astype(int)][:, None, None]
            xi = int(x)
            img[ys:y1, xi - 1:xi + 2] += t * tint * 0.5
            hy = min(H - 4, max(3, y1 - 3))
            img[hy - 3:hy + 3, xi - 3:xi + 4] += tint * 0.4
        return img
    return frame, 60


def scene_candle_glow(rng, P):
    """Candles in a dark room: flickering flames, warm glow, rising embers, table reflection."""
    table = int(H * 0.8)
    base = np.broadcast_to(vgrad([(0, P["bg"][0]), (0.8, P["bg"][1]), (1, P["bg"][0])]), (H, W, 3)).copy()
    n = int(rng.integers(3, 6))
    xs = np.sort(rng.uniform(0.25, 0.75, n)) * W
    for i in range(1, n):                                 # keep candles apart
        xs[i] = max(xs[i], xs[i - 1] + 150)
    xs = xs[xs < W - 120]
    candles = []
    for cx in xs:
        w = rng.uniform(34, 58)
        top = table - rng.uniform(170, 380)
        body = (np.abs(XX - cx) < w) & (YY > top) & (YY < table)
        shade = np.clip(np.cos((XX - cx) / w * np.pi / 2), 0, 1) ** 0.6
        lit = np.exp(-np.clip(YY - top, 0, None) / 140)
        col = rgb(P["wax"]) * (0.2 + 0.8 * shade)[..., None] * (0.16 + 0.55 * lit)[..., None]
        base = np.where(body[..., None], col, base)
        candles.append((cx, top, rng.uniform(0.85, 1.15), [int(k) for k in rng.integers(3, 11, 3)],
                        rng.uniform(0, 2 * np.pi, 3), radial(cx, top - 50, 330)))
    refl_h = H - table
    base[table:] = base[table - refl_h:table][::-1] * 0.25 + rgb(P["bg"][0]) * 0.5
    embers = Rising(rng, 30, W * 0.2, W * 0.8, H * 0.05, table - 40, 5, P["flame"][1], 0.5)
    fh, fw = 150, 44
    v = np.linspace(0, 1, fh, dtype=np.float32)[:, None]          # 0 = tip, 1 = base
    u = np.arange(-fw, fw + 1, dtype=np.float32)[None, :]

    def frame(ph):
        img = base.copy()
        for cx, top, scale, ks, ps, glow in candles:
            flick = 1 + 0.07 * np.sin(ks[0] * ph + ps[0]) + 0.04 * np.sin(ks[1] * ph + ps[1])
            sway = 4 * np.sin(ks[2] * ph + ps[2])
            img += glow * rgb(P["glow"]) * (0.17 * flick)
            width = 17 * scale * np.sqrt(v) * (1 - v) ** 0.35 + 1e-3
            fl = np.exp(-((u - sway * (1 - v)) / width) ** 2 * 1.5) * (v > 0.02)
            core = np.exp(-((u - sway * (1 - v)) / (width * 0.45)) ** 2) * np.clip(v - 0.45, 0, 1) * 2
            patch = fl[..., None] * rgb(P["flame"][1]) + core[..., None] * rgb(P["flame"][0])
            rows = int(fh * scale * flick)
            ys = int(top - rows + 6)
            xi = int(cx)
            if ys < 0 or xi - fw < 0 or xi + fw + 1 > W:
                continue
            src = patch[np.linspace(0, fh - 1, rows).astype(int)]
            img[ys:ys + rows, xi - fw:xi + fw + 1] += src * 1.4
        embers.draw(img, ph)
        img[table:] += img[table - refl_h:table][::-1] * 0.08
        return img
    return frame, 60


def scene_lotus_pond(rng, P):
    """Still pond at dusk: glowing lotus flowers, lily pads, slow ripple rings, fireflies."""
    from PIL import ImageDraw
    w = P["water"]
    base = np.broadcast_to(vgrad([(0, w[0]), (0.45, w[1]), (1, w[2])]), (H, W, 3)).copy()
    caust = noise2d(LH, 360, 1.6, rng)
    ss = 2
    layer = Image.new("RGBA", (W * ss, H * ss), (0, 0, 0, 0))
    dr = ImageDraw.Draw(layer)
    for _ in range(int(rng.integers(7, 12))):            # lily pads (ellipses with a notch)
        px, py = rng.uniform(0, W), rng.uniform(H * 0.35, H * 0.98)
        rx = rng.uniform(40, 110) * (0.5 + py / H)
        ry = rx * 0.38
        c = tuple(int(min(255, 255 * v)) for v in rgb(P["pad"]) * rng.uniform(0.8, 1.15))
        box = [(px - rx) * ss, (py - ry) * ss, (px + rx) * ss, (py + ry) * ss]
        dr.ellipse(box, fill=c + (235,))
        a0 = rng.uniform(0, 360)
        dr.pieslice(box, a0, a0 + 25, fill=(0, 0, 0, 0))
    flowers = []
    for _ in range(int(rng.integers(2, 4))):
        fx, fy = rng.uniform(W * 0.2, W * 0.8), rng.uniform(H * 0.45, H * 0.85)
        size = rng.uniform(95, 150) * (0.6 + fy / H)
        flowers.append((fx, fy, size))
        for ring, (n_p, ln, outer) in enumerate([(8, 1.0, True), (6, 0.75, False), (5, 0.45, False)]):
            col = tuple(int(255 * v) for v in rgb(P["petal"][0 if outer else 1]))
            for k in range(n_p):
                ang = np.pi * (0.05 + 0.9 * k / max(1, n_p - 1)) + ring * 0.12
                tipx = fx + np.cos(ang) * size * ln
                tipy = fy - np.sin(ang) * size * ln * 0.95 - size * 0.15 * ring
                side = 0.26 * size * (1 - 0.2 * ring)
                nx, ny = -np.sin(ang), -np.cos(ang) * 0.6
                ts = np.linspace(0, 1, 14)
                bulge = side * np.sin(np.pi * ts) ** 0.7 * (1 - 0.35 * ts)      # rounded, slightly pointed tip
                left = [(fx + (tipx - fx) * t + nx * b, fy + (tipy - fy) * t + ny * b) for t, b in zip(ts, bulge)]
                right = [(fx + (tipx - fx) * t - nx * b, fy + (tipy - fy) * t - ny * b) for t, b in zip(ts, bulge)]
                pts = left + right[::-1]
                dr.polygon([(x * ss, y * ss) for x, y in pts], fill=col + (245,),
                           outline=tuple(min(255, c + 30) for c in col) + (255,))
    layer = layer.resize((W, H), Image.LANCZOS)
    la = np.asarray(layer, dtype=np.float32) / 255
    alpha, colr = la[..., 3:4], la[..., :3]
    glows = [radial(fx, fy - s * 0.3, s * 2.4) for fx, fy, s in flowers]
    centers = [(rng.uniform(0, LW), rng.uniform(LH * 0.35, LH), int(rng.integers(1, 3)), rng.uniform(0, 1))
               for _ in range(5)]
    gy, gx = np.mgrid[0:LH, 0:LW].astype(np.float32)
    dists = [np.sqrt((gx - cx) ** 2 + ((gy - cy) / 0.38) ** 2) for cx, cy, _, _ in centers]
    flies = Particles(rng, 22, 0, W, H * 0.25, H * 0.8, 8, P["firefly"], 0.55)

    def frame(ph):
        img = base.copy()
        frac = ph / (2 * np.pi)
        c = up(drift(caust, 360 * frac), H)[..., None]
        img *= 0.9 + 0.2 * c
        rings = np.zeros((LH, LW), np.float32)
        for (cx, cy, k, off), d in zip(centers, dists):
            for lag in (0.0, 0.5):
                rr = (off + lag + k * frac) % 1.0
                rings += np.exp(-((d - rr * 140) / 1.6) ** 2) * (1 - rr) ** 1.5
        img += up(rings, H)[..., None] * rgb(P["ripple"]) * 0.11
        img = img * (1 - alpha) + colr * alpha
        for g in glows:
            img += g * rgb(P["glow"]) * (0.10 + 0.05 * (0.5 - 0.5 * np.cos(6 * ph)))
        flies.draw(img, ph)
        return img
    return frame, 60


# ── catalog: what Claude can choose from ───────────────────────────────────────

VARIANTS: dict[str, dict[str, dict]] = {
    "moonlit_lake": {
        "midnight_blue": {"sky": ["#02051a", "#0b1940", "#2c4378"], "glow": "#3a5590", "halo": "#c8d4ff",
                          "moon": "#f4f1e4", "mountains": ["#22335e", "#121c3a", "#080f24"],
                          "water": "#060c20", "spark": "#cfe0ff", "glitter": "#e8eeff", "star": "#dfe8ff"},
        "violet_dusk": {"sky": ["#0a0520", "#2a1450", "#6a3a8a"], "glow": "#8a5ab0", "halo": "#f0d8ff",
                        "moon": "#fff0f4", "mountains": ["#3a2458", "#22143a", "#120a22"],
                        "water": "#0c0618", "spark": "#f0c8ff", "glitter": "#ffe8ff", "star": "#f4e8ff"},
        "teal_night": {"sky": ["#010d14", "#063040", "#1f6a78"], "glow": "#2f8090", "halo": "#d0fff8",
                       "moon": "#eafff8", "mountains": ["#12404a", "#0a2a32", "#04161c"],
                       "water": "#031015", "spark": "#b8fff0", "glitter": "#e0fff8", "star": "#e0fff8"},
    },
    "aurora": {
        "emerald": {"sky": ["#01030a", "#041427", "#0c2c3f"], "mountains": ["#1a2c3c", "#0a141d", "#03080d"],
                    "low": "#3dffa0", "high": "#a050ff", "water": "#02070c"},
        "pink_violet": {"sky": ["#03020c", "#12082a", "#2a1640"], "mountains": ["#2a2040", "#140e24", "#06040c"],
                        "low": "#ff5fb0", "high": "#7a5cff", "water": "#06030c"},
        "ice_blue": {"sky": ["#00040c", "#041a30", "#0c3450"], "mountains": ["#1c3448", "#0c1a26", "#030a10"],
                     "low": "#40e0ff", "high": "#5a7cff", "water": "#020810"},
    },
    "sunset_ocean": {
        "golden": {"sky": ["#1c1442", "#4c2a70", "#b54f7c", "#f08a5d", "#ffcf87"], "glow": "#ff9a5a",
                   "core": "#ffe0a0", "sun": "#fff4d6", "cloud": ["#5b2f6b", "#c0607a", "#ffa070"],
                   "water": "#2a1838", "tint": "#ffc890", "glitter": "#ffe2a8"},
        "pink_dusk": {"sky": ["#2a1a4a", "#6a3a8a", "#d8709a", "#ffa8a0", "#ffe0c8"], "glow": "#ff90b0",
                      "core": "#ffe8e0", "sun": "#fff6f0", "cloud": ["#5a3a7a", "#c070a0", "#ffb0b0"],
                      "water": "#2a1a40", "tint": "#ffd0d8", "glitter": "#fff0f0"},
        "crimson": {"sky": ["#120818", "#4a1430", "#b0303a", "#ff7a3a", "#ffc070"], "glow": "#ff6030",
                    "core": "#ffd080", "sun": "#fff0c0", "cloud": ["#401020", "#a03040", "#ff8040"],
                    "water": "#200810", "tint": "#ffb080", "glitter": "#ffd8a0"},
    },
    "misty_forest": {
        "dawn": {"sky": ["#8fb2cf", "#d7d9d6", "#f5dcc2"], "sun_glow": "#fff0cc", "sun_core": "#fffbe8",
                 "rays": "#fff1d0", "trees": ["#9fb4c0", "#6f8e92", "#3d5c5a", "#1d3530", "#0b1a17"],
                 "fog": "#f3eee6", "dust": "#fff3d0"},
        "golden_hour": {"sky": ["#d8a070", "#f0c090", "#fde0b8"], "sun_glow": "#ffd090", "sun_core": "#fff4d8",
                        "rays": "#ffe0a0", "trees": ["#c0a080", "#8a7a58", "#5a5236", "#2e2a1a", "#141008"],
                        "fog": "#fbe8d0", "dust": "#ffe8b0"},
        "blue_morning": {"sky": ["#5a7fa8", "#9ab4d0", "#d8e4ee"], "sun_glow": "#e8f0ff", "sun_core": "#ffffff",
                         "rays": "#e0ecff", "trees": ["#7f98b0", "#557088", "#2f4a5e", "#162a38", "#08141c"],
                         "fog": "#e6eef6", "dust": "#e8f0ff"},
    },
    "cosmic": {
        "violet_blue": {"bg": ["#03020c", "#070418", "#020108"], "neb1": "#c040a0", "neb2": "#3070ff",
                        "core": "#6040a0"},
        "teal_gold": {"bg": ["#010608", "#03101a", "#010406"], "neb1": "#20b0a0", "neb2": "#e0a040",
                      "core": "#306a70"},
        "rose": {"bg": ["#08020a", "#140618", "#050106"], "neb1": "#ff6080", "neb2": "#a040ff",
                 "core": "#803060"},
    },
    "rain_window": {
        "city_night": {"bg": ["#05070e", "#10141e"], "bokeh": ["#ffb050", "#ff7040", "#60a0ff", "#ffe0a0"],
                       "drop": "#c8d8ff"},
        "cozy_amber": {"bg": ["#0a0604", "#1a100a"], "bokeh": ["#ffb060", "#ffd090", "#ff8040"],
                       "drop": "#ffe0c0"},
        "blue_rain": {"bg": ["#02060c", "#081420"], "bokeh": ["#4090ff", "#60d0ff", "#a0b0ff"],
                      "drop": "#d0e8ff"},
    },
    "candle_glow": {
        "amber": {"bg": ["#050302", "#1a0e06"], "wax": "#f0e2c8", "flame": ["#fff8e0", "#ff9a30"],
                  "glow": "#ff8a30"},
        "rose": {"bg": ["#060204", "#1c0a10"], "wax": "#f4d8dc", "flame": ["#fff4ec", "#ff8a60"],
                 "glow": "#ff6a70"},
        "temple_gold": {"bg": ["#040302", "#1e1406"], "wax": "#f4dca0", "flame": ["#fffbe8", "#ffb030"],
                        "glow": "#ffb040"},
    },
    "lotus_pond": {
        "twilight_violet": {"water": ["#120a24", "#1e1638", "#0a0814"], "pad": "#1e4a32",
                            "petal": ["#e88ac8", "#ffd0ec"], "glow": "#ff80d0", "ripple": "#c0a0ff",
                            "firefly": "#ffe8a0"},
        "dawn_pink": {"water": ["#3a2a40", "#6a4a60", "#2a1c2c"], "pad": "#2a5a3a",
                      "petal": ["#ffa0c0", "#fff0f4"], "glow": "#ffb0c8", "ripple": "#ffd8e8",
                      "firefly": "#fff0c0"},
        "emerald": {"water": ["#021410", "#06302a", "#020c0a"], "pad": "#2a6a3a",
                    "petal": ["#f0f0ff", "#fffbe0"], "glow": "#a0ffd8", "ripple": "#80ffd0",
                    "firefly": "#e0ffa0"},
    },
}

SCENE_INFO: dict[str, str] = {
    "moonlit_lake": "full moon over a mountain lake, twinkling stars, rippling reflections (sleep, calm)",
    "aurora": "northern lights waving over mountains and a still lake (sleep, wonder, deep meditation)",
    "sunset_ocean": "sun setting on the sea, drifting clouds, golden glitter on waves (relaxation, stress relief)",
    "misty_forest": "pine forest with rolling fog and light rays (focus, morning, nature)",
    "cosmic": "slow-drifting nebula and star field (chakra, spiritual, deep meditation, sleep)",
    "rain_window": "rain sliding down a window, blurred lights behind (rain sleep, cozy, study)",
    "candle_glow": "candles flickering in a dark room, rising embers (meditation, tibetan bowls, prayer)",
    "lotus_pond": "glowing lotus flowers on a still pond, ripples, fireflies (chakra, healing, yoga)",
}

SCENES = {
    "moonlit_lake": scene_moonlit_lake,
    "aurora": scene_aurora,
    "sunset_ocean": scene_sunset_ocean,
    "misty_forest": scene_misty_forest,
    "cosmic": scene_cosmic,
    "rain_window": scene_rain_window,
    "candle_glow": scene_candle_glow,
    "lotus_pond": scene_lotus_pond,
}

_VIGNETTE = (1 - 0.35 * (((XX - W / 2) / (W / 2)) ** 2 + ((YY - H / 2) / (H / 2)) ** 2) / 2)[..., None]


def resolve(name: str, variant: str | None) -> tuple[str, str, dict]:
    """(scene, variant, palette); an unknown variant falls back to the scene's first one."""
    if name not in SCENES:
        raise ValueError(f"unknown scene {name!r}")
    vs = VARIANTS[name]
    v = variant if variant in vs else next(iter(vs))
    return name, v, vs[v]


def _finish(img: np.ndarray, dither: np.ndarray) -> bytes:
    img = np.clip(img * _VIGNETTE, 0, 1)
    img = img / (1 + 0.15 * img) * 1.15               # gentle highlight roll-off
    return np.clip(img * 255 + dither, 0, 255).astype(np.uint8).tobytes()


def render_scene(name: str, variant: str | None, out: Path, seed: int = 0,
                 preview_png: Path | None = None, crf: int = 18) -> Path:
    """Render one full seamless period of a scene to *out* (H.264). Skips if it exists."""
    if out.exists():
        return out
    name, variant, pal = resolve(name, variant)
    rng = np.random.default_rng(seed)
    frame_fn, period = SCENES[name](rng, pal)
    n = int(period * FPS)
    dither = rng.uniform(-0.7, 0.7, (H, W, 3)).astype(np.float32)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.stem + ".part.mp4")
    proc = subprocess.Popen(
        [FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
         "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-tune", "film",
         "-pix_fmt", "yuv420p", "-g", str(FPS * 2), str(part)],
        stdin=subprocess.PIPE,
    )
    try:
        for i in range(n):
            data = _finish(frame_fn(2 * np.pi * i / n), dither)
            if preview_png is not None and i == n // 3:
                Image.frombytes("RGB", (W, H), data).save(preview_png, quality=92)
            proc.stdin.write(data)
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed rendering scene {name}")
        part.replace(out)
    finally:
        if proc.poll() is None:          # close the encoder first: Windows can't delete a file it still holds
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.kill()
            proc.wait()
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
    return out


def preview(name: str, variant: str | None, out: Path, seed: int = 0, ph: float = 1.0) -> Path:
    name, variant, pal = resolve(name, variant)
    frame_fn, _ = SCENES[name](np.random.default_rng(seed), pal)
    Image.frombytes("RGB", (W, H), _finish(frame_fn(ph), np.zeros((H, W, 3), np.float32))).save(out)
    return out


if __name__ == "__main__":
    # python -m meditation.scenes <scene> [variant] [out.png]   -> one still preview frame
    nm = sys.argv[1]
    var = sys.argv[2] if len(sys.argv) > 2 else None
    preview(nm, var, Path(sys.argv[3] if len(sys.argv) > 3 else f"{nm}.png"))
