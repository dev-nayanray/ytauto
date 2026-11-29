"""
Animated meditation scenes painted entirely in code. They need no stock
footage, no API keys and no copyrighted material.

Every scene is a *seamless loop*: all motion (twinkling stars, water ripples,
drifting clouds/fog, aurora waves, light rays, floating particles) is periodic
over the scene's period T, so the clip can repeat forever without a visible jump.

    python meditation_scenes.py moonlit_lake out.mp4      # render one scene
    python meditation_scenes.py --preview moonlit_lake    # one PNG frame

Scenes: moonlit_lake, aurora, sunset_ocean, misty_forest, cosmic.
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


# ── scenes ─────────────────────────────────────────────────────────────────────
# Each returns (frame_fn(ph) -> float32 HxWx3 in 0..1, period seconds).
# ph runs 0 → 2π over the period; every animation uses integer multiples of ph.

def scene_moonlit_lake(rng):
    y0 = int(H * 0.64)
    base = np.broadcast_to(vgrad([(0, "#02051a"), (0.4, "#0b1940"), (0.64, "#2c4378"), (1, "#2c4378")]),
                           (H, W, 3)).copy()
    cx, cy, r = W * 0.72, H * 0.21, 44
    glow = radial(cx, cy, 380)
    base += glow * rgb("#3a5590") * 0.55 + radial(cx, cy, 110) * rgb("#c8d4ff") * 0.35
    d = np.sqrt((XX - cx) ** 2 + (YY - cy) ** 2)
    moon = np.clip(r - d, 0, 1)[..., None]
    tex = (0.88 + 0.12 * gaussian_filter(rng.random((H, W)).astype(np.float32), 6) * 3)[..., None]
    base = blend(base, rgb("#f4f1e4") * tex, moon)
    alphas = []
    for b, amp, col in [(y0 - 120, 150, "#22335e"), (y0 - 60, 120, "#121c3a"), (y0 - 12, 55, "#080f24")]:
        a = ridge_alpha(ridge(rng, b, amp), y0)
        base = blend(base, rgb(col), a)
        alphas.append(a)
    sky_mask = (1 - np.maximum.reduce(alphas))[..., 0] * (1 - moon[..., 0])
    stars = Stars(rng, 2600, y0, sky_mask)
    glit_a = noise2d(H - y0, W, 0.35, rng)
    glit_b = noise2d(H - y0, W, 0.35, rng)
    j = np.arange(H - y0, dtype=np.float32)[:, None]
    column = np.exp(-(((np.arange(W) - cx)[None, :]) / (25 + 260 * j / (H - y0))) ** 2)
    sparks = Particles(rng, 26, 0, W, y0 + 20, H - 30, 9, "#cfe0ff", 0.5)

    def frame(ph):
        img = base.copy()
        img[:y0] += stars.at(ph) * rgb("#dfe8ff")
        img += glow * rgb("#3a5590") * 0.12 * (0.5 - 0.5 * np.cos(6 * ph))     # 10 s "breath"
        reflect(img, y0, ph, "#060c20")
        shift = int((H - y0) * ph / (2 * np.pi)) % (H - y0)
        g = np.roll(glit_a, shift, 0) * np.roll(glit_b, -shift, 1)
        img[y0:] += (np.clip((g - 0.42) * 9, 0, 1) * column)[..., None] * rgb("#e8eeff") * 0.9
        sparks.draw(img, ph)
        return img
    return frame, 60


def scene_aurora(rng):
    y0 = int(H * 0.66)
    base = np.broadcast_to(vgrad([(0, "#01030a"), (0.45, "#041427"), (0.66, "#0c2c3f"), (1, "#0c2c3f")]),
                           (H, W, 3)).copy()
    alphas = []
    for b, amp, col in [(y0 - 190, 95, "#1a2c3c"), (y0 - 85, 55, "#0a141d"), (y0 - 25, 22, "#03080d")]:
        a = ridge_alpha(ridge(rng, b, amp, 2.0), y0)
        alphas.append(a)
    sky_mask = (1 - np.maximum.reduce(alphas))[..., 0]
    stars = Stars(rng, 3200, y0, sky_mask)
    ha = y0 // 4
    yy = np.arange(ha, dtype=np.float32)[:, None]
    xx = np.arange(LW, dtype=np.float32)[None, :]
    rays = [noise1d(LW, 0.9, rng) for _ in range(2)]
    curtains = [(0.42, 0.13, 1, 0.0), (0.30, 0.09, 2, 1.7)]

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
    for a, col in zip(alphas, ["#1a2c3c", "#0a141d", "#03080d"]):
        stat = blend(stat, rgb(col), a)

    def frame(ph):
        img = stat.copy()
        g, p = aurora(ph)
        light = (g[..., None] * rgb("#3dffa0") * 0.85 + p[..., None] * rgb("#a050ff") * 0.6)
        img[:y0] += (light + stars.at(ph) * rgb("#e6f0ff")) * sky_mask[:y0, :, None]
        # aurora faintly lights the far ridge
        img[:y0] += light * alphas[0][:y0] * (1 - alphas[1][:y0]) * 0.12
        reflect(img, y0, ph, "#02070c", dark=0.6)
        return img
    return frame, 60


def scene_sunset_ocean(rng):
    y0 = int(H * 0.6)
    base = np.broadcast_to(vgrad([(0, "#1c1442"), (0.25, "#4c2a70"), (0.45, "#b54f7c"),
                                  (0.56, "#f08a5d"), (0.6, "#ffcf87"), (1, "#ffcf87")]), (H, W, 3)).copy()
    cx, cy = W * 0.5, y0 - 40
    glow = radial(cx, cy, 520)
    base += glow * rgb("#ff9a5a") * 0.45 + radial(cx, cy, 150) * rgb("#ffe0a0") * 0.5
    d = np.sqrt((XX - cx) ** 2 + (YY - cy) ** 2)
    base = blend(base, rgb("#fff4d6") * 1.8, np.clip(72 - d, 0, 1)[..., None])
    base[y0 - 2:y0] = base[y0 - 3]
    hc = y0 // 4
    tex = noise2d(hc, 320, 2.3, rng)
    band = np.exp(-((np.arange(hc) / hc - 0.38) / 0.2) ** 2).astype(np.float32)[:, None]
    ccol = vgrad([(0, "#5b2f6b"), (0.55, "#c0607a"), (1, "#ffa070")], y0)
    j = np.arange(H - y0, dtype=np.float32)[:, None]
    column = np.exp(-(((np.arange(W) - cx)[None, :]) / (40 + 420 * j / (H - y0))) ** 2)
    glit_a = noise2d(H - y0, W, 0.3, rng)
    glit_b = noise2d(H - y0, W, 0.3, rng)

    def frame(ph):
        img = base.copy()
        dens = drift(tex, 320 * ph / (2 * np.pi)) * band
        dens = up(np.clip((dens - 0.33) * 2.6, 0, 1), y0)[..., None]
        img[:y0] = blend(img[:y0], ccol, dens * 0.9)
        img += glow * rgb("#ff9a5a") * 0.08 * (0.5 - 0.5 * np.cos(6 * ph))
        reflect(img, y0, ph, "#2a1838", dark=0.7)
        img[y0:] *= rgb("#ffc890")
        shift = int((H - y0) * ph / (2 * np.pi)) % (H - y0)
        g = np.roll(glit_a, shift, 0) * np.roll(glit_b, -2 * shift, 1)
        img[y0:] += (np.clip((g - 0.38) * 7, 0, 1) * column)[..., None] * rgb("#ffe2a8")
        return img
    return frame, 60


def scene_misty_forest(rng):
    base = np.broadcast_to(vgrad([(0, "#8fb2cf"), (0.35, "#d7d9d6"), (0.55, "#f5dcc2"), (1, "#f5dcc2")]),
                           (H, W, 3)).copy()
    cx, cy = W * 0.74, H * 0.26
    base += radial(cx, cy, 380) * rgb("#fff0cc") * 0.32 + radial(cx, cy, 70) * rgb("#fffbe8") * 0.45
    ang = np.arctan2(YY - cy, XX - cx)
    idx = ((ang + np.pi) / (2 * np.pi) * 2048).astype(np.int32) % 2048
    fall = np.exp(-np.sqrt((XX - cx) ** 2 + (YY - cy) ** 2) / 900) * (YY > cy - 50)
    ray_a = (np.clip(noise1d(2048, 0.8, rng), 0, 1)[idx] * fall)[..., None]
    ray_b = (np.clip(noise1d(2048, 0.8, rng), 0, 1)[idx] * fall)[..., None]
    layers = []
    specs = [(0.50, 40, 70, 90, "#9fb4c0"), (0.60, 35, 60, 130, "#6f8e92"), (0.72, 30, 45, 170, "#3d5c5a"),
             (0.85, 25, 35, 220, "#1d3530"), (0.99, 20, 22, 300, "#0b1a17")]
    for i, (by, amp, trees, th, col) in enumerate(specs):
        p = ridge(rng, H * by, amp, 1.6, trees, th)
        a = ridge_alpha(p)
        top = int(max(0, p.min() - 2))
        fog = noise2d(LH, 240 if i % 2 else 320, 2.0, rng)
        fy = np.exp(-((np.arange(H) - H * by + 30) / 90) ** 2).astype(np.float32)[:, None]
        layers.append((a[top:], top, rgb(col), fog, fy, 1 if i % 2 else -1))
    dust = Particles(rng, 55, 0, W, H * 0.2, H * 0.85, 7, "#fff3d0", 0.35)

    def frame(ph):
        img = base.copy()
        w = 0.5 - 0.5 * np.cos(ph)
        img += (ray_a * (1 - w) + ray_b * w) * rgb("#fff1d0") * (0.22 + 0.06 * np.sin(6 * ph))
        for a, top, col, fog, fy, direction in layers:
            img[top:] = blend(img[top:], col, a)
            tw = fog.shape[1]
            f = up(drift(fog, direction * tw * ph / (2 * np.pi)), H)
            fa = (np.clip((f - 0.3) * 1.6, 0, 1) * fy * 0.55)[..., None]
            img[:] = blend(img, rgb("#f3eee6"), fa)
        dust.draw(img, ph)
        return img
    return frame, 60


def scene_cosmic(rng):
    base = np.broadcast_to(vgrad([(0, "#03020c"), (0.5, "#070418"), (1, "#020108")]), (H, W, 3)).copy()
    t1, t2 = noise2d(LH, 400, 2.4, rng), noise2d(LH, 300, 2.2, rng)
    stars = Stars(rng, 5200, H)
    core = radial(W * 0.5, H * 0.5, 520)
    band = (np.exp(-((YY - (H * 0.55 - (XX - W / 2) * 0.35)) / 260) ** 2))[..., None]

    def frame(ph):
        img = base.copy()
        n1 = up(drift(t1, 400 * ph / (2 * np.pi)), H)[..., None]
        n2 = up(drift(t2, -300 * ph / (2 * np.pi)), H)[..., None]
        neb = (np.clip(n1 - 0.35, 0, 1) ** 1.6 * rgb("#c040a0") * 1.6
               + np.clip(n2 - 0.35, 0, 1) ** 1.6 * rgb("#3070ff") * 1.5) * band
        img += neb + core * rgb("#6040a0") * (0.10 + 0.06 * (0.5 - 0.5 * np.cos(6 * ph)))
        img += stars.at(ph) * rgb("#eef0ff")
        return img
    return frame, 60


SCENES = {
    "moonlit_lake": scene_moonlit_lake,
    "aurora": scene_aurora,
    "sunset_ocean": scene_sunset_ocean,
    "misty_forest": scene_misty_forest,
    "cosmic": scene_cosmic,
}

_VIGNETTE = (1 - 0.35 * (((XX - W / 2) / (W / 2)) ** 2 + ((YY - H / 2) / (H / 2)) ** 2) / 2)[..., None]


def _finish(img: np.ndarray, dither: np.ndarray) -> bytes:
    img = np.clip(img * _VIGNETTE, 0, 1)
    img = img / (1 + 0.15 * img) * 1.15               # gentle highlight roll-off
    return np.clip(img * 255 + dither, 0, 255).astype(np.uint8).tobytes()


def render_scene(name: str, out: Path, seed: int = 0) -> Path:
    """Render one full period of *name* to *out* (H.264). Skips if it exists."""
    if out.exists():
        return out
    rng = np.random.default_rng(seed)
    frame_fn, period = SCENES[name](rng)
    n = int(period * FPS)
    dither = rng.uniform(-0.7, 0.7, (H, W, 3)).astype(np.float32)
    part = out.with_name(out.stem + ".part.mp4")
    proc = subprocess.Popen(
        [FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-tune", "film",
         "-pix_fmt", "yuv420p", "-g", str(FPS * 2), str(part)],
        stdin=subprocess.PIPE,
    )
    try:
        for i in range(n):
            proc.stdin.write(_finish(frame_fn(2 * np.pi * i / n), dither))
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed rendering scene {name}")
        part.replace(out)
    finally:
        if proc.poll() is None:
            proc.kill()
        part.unlink(missing_ok=True)
    return out


def preview(name: str, out: Path, seed: int = 0, ph: float = 1.0) -> None:
    rng = np.random.default_rng(seed)
    frame_fn, _ = SCENES[name](rng)
    data = _finish(frame_fn(ph), np.zeros((H, W, 3), np.float32))
    Image.frombytes("RGB", (W, H), data).save(out)


if __name__ == "__main__":
    if sys.argv[1] == "--preview":
        preview(sys.argv[2], Path(sys.argv[3] if len(sys.argv) > 3 else f"{sys.argv[2]}.png"))
    else:
        render_scene(sys.argv[1], Path(sys.argv[2]))
