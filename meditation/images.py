"""
Images for meditation videos.

Order with image_source="auto":
  1. AI generation — OpenAI (OPENAI_API_KEY) or Stability (STABILITY_API_KEY)
  2. Pexels photos  — PEXELS_API_KEY (already used by the main pipeline)
  3. Generated art  — drawn locally with Pillow: gradients, soft light orbs,
                      a horizon glow and an optional mandala. Never fails, free.
Each provider fills whatever the previous one couldn't, so a video always
gets its full set of images.

All images are normalised to JPEGs slightly larger than the video frame
(margin for the slow zoom). Pexels requires a credit line — collected in
credits and added to the description by meditation.seo.
"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
import math
import os
import random
from dataclasses import dataclass, field
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter

logger = logging.getLogger(__name__)

OPENAI_URL = "https://api.openai.com/v1/images/generations"
STABILITY_URL = "https://api.stability.ai/v2beta/stable-image/generate/core"
PEXELS_URL = "https://api.pexels.com/v1/search"

# Rough list prices, logged to the cost tracker so AI images count toward the budget.
COST_PER_IMAGE = {"openai": 0.063, "stability": 0.03}

_VARIATIONS = [
    "at dawn", "at golden hour", "at blue hour", "under soft moonlight", "in gentle mist",
    "wide panoramic view", "from a high viewpoint", "with soft bokeh light", "minimalist composition",
    "with calm reflections", "after light rain", "in pastel tones",
]


@dataclass
class ImageSet:
    paths: list[Path] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)        # provider per image
    credits: list[str] = field(default_factory=list)        # "Photo by X on Pexels: url"

    def add(self, path: Path, source: str, credit: str | None = None) -> None:
        self.paths.append(path)
        self.sources.append(source)
        if credit and credit not in self.credits:
            self.credits.append(credit)


# ── normalisation ───────────────────────────────────────────────────────────────

def normalise(raw: bytes | Image.Image, dest: Path, width: int, height: int, margin: float = 1.12) -> Path:
    """Cover-crop to the video aspect at margin× the frame size, save as JPEG."""
    img = raw if isinstance(raw, Image.Image) else Image.open(io.BytesIO(raw))
    img = img.convert("RGB")
    tw, th = int(width * margin), int(height * margin)
    scale = max(tw / img.width, th / img.height)
    img = img.resize((max(tw, int(img.width * scale + 0.5)), max(th, int(img.height * scale + 0.5))), Image.LANCZOS)
    left, top = (img.width - tw) // 2, (img.height - th) // 2
    img = img.crop((left, top, left + tw, top + th))
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.stem + ".part" + dest.suffix)
    img.save(part, "JPEG", quality=92, optimize=True)
    part.replace(dest)
    return dest


# ── AI providers ────────────────────────────────────────────────────────────────

def _ai_provider(preferred: str) -> str | None:
    have_openai = bool(os.environ.get("OPENAI_API_KEY"))
    have_stability = bool(os.environ.get("STABILITY_API_KEY"))
    if preferred == "openai":
        return "openai" if have_openai else None
    if preferred == "stability":
        return "stability" if have_stability else None
    return "openai" if have_openai else ("stability" if have_stability else None)


def _budget_ok() -> bool:
    try:
        from cost_tracker import check_budget
        return bool(check_budget().get("within_budget", True))
    except Exception:
        return True


def generate_ai_image(prompt: str, provider: str, model: str = "gpt-image-1", timeout: int = 180) -> bytes:
    """One AI image as raw bytes. Raises on any API error."""
    if provider == "openai":
        resp = requests.post(
            OPENAI_URL, timeout=timeout,
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}", "Content-Type": "application/json"},
            json={"model": model, "prompt": prompt, "size": "1536x1024", "n": 1},
        )
        resp.raise_for_status()
        data = resp.json()["data"][0]
        if data.get("b64_json"):
            return base64.b64decode(data["b64_json"])
        if data.get("url"):                       # older models may return a URL
            r = requests.get(data["url"], timeout=timeout)
            r.raise_for_status()
            return r.content
        raise RuntimeError("OpenAI image response had no image data")
    if provider == "stability":
        resp = requests.post(
            STABILITY_URL, timeout=timeout,
            headers={"Authorization": f"Bearer {os.environ['STABILITY_API_KEY']}", "Accept": "image/*"},
            files={"none": ("", "")},
            data={"prompt": prompt, "aspect_ratio": "16:9", "output_format": "jpeg",
                  "negative_prompt": "text, watermark, logo, people, faces, blurry, low quality"},
        )
        resp.raise_for_status()
        return resp.content
    raise ValueError(f"unknown AI provider {provider!r}")


def _from_ai(theme: dict, n: int, work: Path, s, out: ImageSet, slug: str) -> None:
    provider = _ai_provider(s.ai_provider)
    if not provider:
        return
    rng = random.Random(slug)
    variations = rng.sample(_VARIATIONS, k=len(_VARIATIONS))
    failures = 0
    for i in range(n):
        if failures >= 3:
            logger.warning("Meditation images: AI provider failing repeatedly — switching to the next source")
            return
        if not _budget_ok():
            logger.warning("Meditation images: monthly budget reached — no more AI images")
            return
        dest = work / f"img_{len(out.paths):03d}_ai.jpg"
        if dest.exists():
            out.add(dest, provider)
            continue
        prompt = f"{theme['ai_prompt']}, {variations[i % len(variations)]}"
        try:
            raw = generate_ai_image(prompt, provider, model=s.openai_image_model)
            normalise(raw, dest, s.width, s.height)
            out.add(dest, provider)
            try:
                from cost_tracker import log_fixed_cost
                log_fixed_cost("meditation_image", f"{provider}:{s.openai_image_model if provider == 'openai' else 'core'}",
                               COST_PER_IMAGE[provider], slug=slug)
            except Exception:
                pass
        except Exception as exc:
            failures += 1
            logger.warning(f"Meditation images: AI image {i} failed ({provider}): {str(exc)[:200]}")


# ── Pexels photos ───────────────────────────────────────────────────────────────

def search_pexels_photos(query: str, per_page: int = 30) -> list[dict]:
    key = os.environ.get("PEXELS_API_KEY", "")
    if not key:
        try:
            from config import PEXELS_API_KEY as key  # type: ignore[no-redef]
        except Exception:
            key = ""
    if not key:
        return []
    resp = requests.get(PEXELS_URL, headers={"Authorization": key}, timeout=30,
                        params={"query": query, "orientation": "landscape", "size": "large", "per_page": per_page})
    resp.raise_for_status()
    return resp.json().get("photos", [])


def _from_pexels(theme: dict, n: int, work: Path, s, out: ImageSet) -> None:
    seen: set = set()
    for query in theme["image_queries"]:
        if len(out.paths) >= n:
            return
        try:
            photos = search_pexels_photos(query)
        except Exception as exc:
            logger.warning(f"Meditation images: Pexels search '{query}' failed: {exc}")
            continue
        for ph in photos:
            if len(out.paths) >= n:
                return
            if ph.get("id") in seen or (ph.get("width") or 0) < 1600:
                continue
            seen.add(ph.get("id"))
            dest = work / f"img_{len(out.paths):03d}_pexels_{ph.get('id')}.jpg"
            credit = f"Photo by {ph.get('photographer', 'unknown')} on Pexels: {ph.get('url', '')}"
            if dest.exists():
                out.add(dest, "pexels", credit)
                continue
            src = ph.get("src", {})
            url = src.get("original") or src.get("large2x")
            if not url:
                continue
            try:
                r = requests.get(url, timeout=60)
                r.raise_for_status()
                normalise(r.content, dest, s.width, s.height)
                out.add(dest, "pexels", credit)
            except Exception as exc:
                logger.warning(f"Meditation images: Pexels download failed: {exc}")


# ── Locally generated art ───────────────────────────────────────────────────────

def generate_art(palette: list, seed: int, width: int = 1920, height: int = 1080) -> Image.Image:
    """Calm abstract artwork: vertical gradient, horizon glow, soft light orbs, optional mandala."""
    rng = random.Random(seed)
    w, h = width // 2, height // 2                 # draw at half size, upscale (smoother + faster)
    cols = palette if len(palette) >= 2 else [(10, 10, 30), (200, 200, 230)]
    import numpy as np
    stops = sorted(rng.sample(cols, k=min(3, len(cols))), key=sum)
    t = np.linspace(0, 1, h)[:, None]
    a, b, c = (np.array(x, dtype=np.float32) for x in (stops[0], stops[1], stops[-1]))
    rows = np.where(t < 0.5, a + (b - a) * (t * 2), b + (c - b) * ((t - 0.5) * 2))
    img = Image.fromarray(np.repeat(rows[:, None, :], w, axis=1).astype(np.uint8), "RGB")
    glow = Image.new("RGB", (w, h), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    horizon = int(h * rng.uniform(0.55, 0.75))
    gd.ellipse((int(-w * 0.2), horizon - h // 5, int(w * 1.2), horizon + h // 5), fill=cols[-1])
    img = Image.blend(img, glow.filter(ImageFilter.GaussianBlur(h // 6)), 0.35)
    orbs = Image.new("RGB", (w, h), (0, 0, 0))
    od = ImageDraw.Draw(orbs)
    for _ in range(rng.randint(10, 22)):
        r = rng.randint(h // 40, h // 10)
        x, y = rng.randint(0, w), rng.randint(0, h)
        od.ellipse((x - r, y - r, x + r, y + r), fill=rng.choice(cols[1:]))
    img = Image.blend(img, orbs.filter(ImageFilter.GaussianBlur(h // 30)), 0.3)
    if rng.random() < 0.5:                          # soft mandala
        m = Image.new("RGB", (w, h), (0, 0, 0))
        md = ImageDraw.Draw(m)
        cx, cy, petals = w // 2, int(h * 0.45), rng.choice([8, 12, 16])
        for ring in range(1, 5):
            rr = ring * h // 14
            for k in range(petals):
                a = 2 * math.pi * k / petals + ring * 0.2
                px_, py_ = cx + rr * math.cos(a), cy + rr * math.sin(a)
                md.ellipse((px_ - rr // 3, py_ - rr // 3, px_ + rr // 3, py_ + rr // 3), outline=cols[-1], width=2)
        img = Image.blend(img, m.filter(ImageFilter.GaussianBlur(2)), 0.25)
    out = img.resize((width, height), Image.LANCZOS).filter(ImageFilter.GaussianBlur(1))
    # Light dither: smooth gradients otherwise show bands, which video encoding amplifies.
    arr = np.asarray(out, dtype=np.int16)
    noise = np.random.default_rng(seed).integers(-2, 3, size=arr.shape, dtype=np.int16)
    return Image.fromarray(np.clip(arr + noise, 0, 255).astype(np.uint8), "RGB")


def _from_generated(theme: dict, n: int, work: Path, s, out: ImageSet, slug: str) -> None:
    base = int(hashlib.sha1(slug.encode()).hexdigest()[:8], 16)
    while len(out.paths) < n:
        i = len(out.paths)
        dest = work / f"img_{i:03d}_art.jpg"
        if not dest.exists():
            normalise(generate_art(theme["palette"], base + i, s.width, s.height), dest, s.width, s.height)
        out.add(dest, "generated")


# ── entry point ─────────────────────────────────────────────────────────────────

def collect_images(theme: dict, count: int, work: Path, s, slug: str) -> ImageSet:
    """Collect *count* unique images (capped at settings.max_unique_images) for one video."""
    work.mkdir(parents=True, exist_ok=True)
    n = max(1, min(count, s.max_unique_images))
    out = ImageSet()
    order = {"auto": ["ai", "pexels", "generated"], "ai": ["ai", "generated"],
             "pexels": ["pexels", "generated"], "generated": ["generated"]}[s.image_source]
    for src in order:
        if len(out.paths) >= n:
            break
        missing = n - len(out.paths)
        if src == "ai":
            _from_ai(theme, missing, work, s, out, slug)
        elif src == "pexels":
            _from_pexels(theme, n, work, s, out)
        else:
            _from_generated(theme, n, work, s, out, slug)
    used = {src: out.sources.count(src) for src in set(out.sources)}
    logger.info(f"Meditation images: {len(out.paths)} unique ({used})")
    return out
