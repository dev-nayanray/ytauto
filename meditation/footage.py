"""
Real filmed footage for meditation videos (visual_mode = "footage").

Sources (combined automatically):
  1. Local 4K footage vault (footage_library/<theme>/ or footage_library/all/)
  2. Pexels Video API (PEXELS_API_KEY)
  3. Pixabay Video API (PIXABAY_API_KEY, optional)

Quality gates before a clip enters a video:
  - URL/tag filter (no people, traffic, logos, text)
  - Local frame inspection: brightness floor per mood, grain in the shadows, detail, flat frames,
    bright daytime clips on night themes
  - Claude Vision preview verification (when vision_verify=True and ANTHROPIC_API_KEY is set):
    rejects signs, billboards, QR codes, people, vehicles, watermarks, off-mood, dull, grainy, hazy
    or urban shots; a clip must score VISION_MIN_SCORE or better
  - The downloaded clip itself is checked again (dark, grainy, without detail, shaky, fast cuts)
  - Unified cinematic color grading per theme (applied in-line with seamless looping); the graded
    loop must still pass the brightness floor
  - A stock clip (Pexels/Pixabay) is used by one video only: data/meditation_footage_used.json
"""
from __future__ import annotations

import base64
import io
import json
import logging
import math
import os
import random
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL import Image

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.pexels.com/videos/search"
PIXABAY_VIDEO_URL = "https://pixabay.com/api/videos/"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}

# Real-footage search terms for each scene type (used after Claude's own query).
SCENE_QUERIES: dict[str, list[str]] = {
    "rain_window": ["rain on window", "rain window night", "raindrops glass", "rainy window cozy"],
    "candle_glow": ["candle flame dark", "candles burning", "fireplace", "cozy fireplace"],
    "moonlit_lake": ["moonlight lake night", "lake night reflection", "calm lake mist"],
    "aurora": ["northern lights", "aurora borealis", "starry night sky"],
    "sunset_ocean": ["ocean sunset waves", "calm sea sunset", "waves beach sunset"],
    "misty_forest": ["misty forest", "foggy forest", "rainy forest", "forest stream"],
    "cosmic": ["starry night sky timelapse", "milky way night", "stars night sky"],
    "lotus_pond": ["lotus pond", "water lily pond", "calm pond water"],
}
# Clips showing these are a poor fit for faceless calm videos (whole words of the clip's title/tags,
# so "cars on street in winter" is caught as well as "car").
_BAD_WORDS = (
    "woman", "women", "man", "men", "people", "person", "girl", "girls", "boy", "boys", "couple", "selfie",
    "dance", "dancing", "party", "traffic", "car", "cars", "truck", "trucks", "bus", "vehicle", "vehicles",
    "motorcycle", "highway", "text", "logo", "sign", "signs", "billboard", "banner", "advertisement",
    "snowmobile", "tourist", "tourists", "crowd", "wedding", "fitness", "hand", "hands", "child", "children",
    "kid", "kids", "family", "portrait", "model",
)
_BAD_PHRASES = ("city street",)
SIMILAR_BITS = 8          # two previews whose 64-bit fingerprints differ in fewer bits look the same

# Unified cinematic FFmpeg color grading filters per theme profile.
COLOR_GRADES: dict[str, str] = {
    # Only contrast, a touch of colour and a soft vignette. No grade darkens the picture: a night clip
    # that passed the checks is already as dark as it should be.
    "cozy_warm": (
        "eq=contrast=1.04:saturation=1.10,"
        "colorbalance=rs=0.04:gs=0.01:bs=-0.04:rm=0.03:bm=-0.03,"
        "vignette=PI/7"
    ),
    "rain_moody": (
        "eq=contrast=1.06:saturation=0.96:gamma=1.02,"
        "colorbalance=rs=-0.03:bs=0.05:rm=-0.02:bm=0.04,"
        "vignette=PI/6.5"
    ),
    "storm_blue": (
        "eq=contrast=1.08:saturation=0.92:gamma=1.02,"
        "colorbalance=rs=-0.05:bs=0.07:rm=-0.03:bm=0.05,"
        "vignette=PI/6"
    ),
    "night_indigo": (
        "eq=contrast=1.06:saturation=0.98:gamma=1.04,"
        "colorbalance=rs=-0.03:bs=0.06:rm=-0.02:bm=0.05,"
        "vignette=PI/6.5"
    ),
    "twilight_teal": (
        "eq=contrast=1.05:saturation=1.10,"
        "colorbalance=rs=-0.02:gs=0.02:bs=0.04:rh=0.02:bh=-0.02,"
        "vignette=PI/7"
    ),
    "cinematic_nature": (
        "eq=contrast=1.05:saturation=1.14,"
        "colorbalance=rs=-0.01:gs=0.01:bs=0.02:rh=0.02:gh=0.01,"
        "vignette=PI/8"
    ),
    "forest_emerald": (
        "eq=contrast=1.05:saturation=1.10,"
        "colorbalance=rs=-0.02:gs=0.03:bs=0.01:rm=-0.02:gm=0.02,"
        "vignette=PI/7"
    ),
    "golden_hour": (
        "eq=contrast=1.05:saturation=1.10,"
        "colorbalance=rs=0.03:gs=0.02:bs=-0.03:rh=0.04:gh=0.02:bh=-0.02,"
        "vignette=PI/7"
    ),
    "sacred_night": (
        "eq=contrast=1.06:saturation=0.96:gamma=1.03,"
        "colorbalance=rs=0.01:bs=0.04:rh=0.03:gh=0.01,"
        "vignette=PI/6.5"
    ),
}


def grade_filter(grade_name: str | None) -> str:
    """Return the FFmpeg color-grading filter chain for *grade_name*, or empty string."""
    if not grade_name:
        return ""
    return COLOR_GRADES.get(str(grade_name).strip(), "")


class FootageUnavailable(RuntimeError):
    """No suitable footage could be found / downloaded (caller falls back to animated scenes)."""


@dataclass
class FootageResult:
    clips: list[tuple[Path, float]]             # (seamless loop, seconds on screen)
    previews: list[Path] = field(default_factory=list)
    credits: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)  # preview filename -> quality score (0..10)
    sources: list[str] = field(default_factory=list)
    parallax: int = 0                           # clips that got the 3D camera move


def api_key() -> str:
    key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not key:
        try:
            from config import PEXELS_API_KEY as key  # type: ignore[no-redef]
        except Exception:
            key = ""
    try:
        from config import is_placeholder
        if is_placeholder(key):
            return ""
    except Exception:
        pass
    return key or ""


def pixabay_api_key() -> str:
    key = os.environ.get("PIXABAY_API_KEY", "").strip()
    try:
        from config import is_placeholder
        if is_placeholder(key):
            return ""
    except Exception:
        pass
    return key


# ── search ──────────────────────────────────────────────────────────────────────

def pick_file(video: dict, width: int, height: int) -> dict | None:
    """The smallest landscape MP4 of *video* that reaches width x height (or the best one close to it)."""
    files = [f for f in video.get("video_files") or []
             if (f.get("file_type") or "").endswith("mp4") and f.get("width") and f.get("height")
             and f["width"] >= f["height"] and f.get("link")]
    if not files:
        return None
    good = [f for f in files if f["height"] >= height and f["width"] >= width]
    if good:
        return min(good, key=lambda f: f["width"] * f["height"])
    best = max(files, key=lambda f: f["width"] * f["height"])
    # Allow a small upscale (e.g. 1440p clip for a 2160p video) but never from low resolution.
    return best if best["height"] >= height * 0.66 and best["height"] >= 720 else None


def _looks_unsuitable(video: dict) -> bool:
    text = " ".join(str(video.get(k) or "") for k in ("url", "tags")).lower()
    words = set(re.findall(r"[a-z]+", text))
    return bool(words & set(_BAD_WORDS)) or any(ph in text.replace("-", " ") for ph in _BAD_PHRASES)


def _match(query: str, text: str) -> float:
    """Share of the query's words found in the clip's description/tags/URL slug."""
    words = [w for w in query.lower().split() if len(w) > 2]
    slug = text.lower().replace("-", " ").replace(",", " ")
    return sum(w.rstrip("s") in slug for w in words) / max(1, len(words))


def search(query: str, width: int, height: int, key: str, session=None, per_page: int = 40,
            page: int = 1) -> list[dict]:
    """
    Candidate Pexels clips for *query*, best first:
    [{id, link, width, height, duration, credit, page}]. *page* 2, 3… bring clips that were not on
    the earlier pages of the same search.
    """
    import requests
    http = session or requests
    r = http.get(SEARCH_URL, headers={"Authorization": key}, timeout=20,
                 params={"query": query, "orientation": "landscape", "per_page": per_page, "page": page,
                         "size": "large" if height >= 2160 else "medium"})
    if r.status_code in (401, 403):
        raise FootageUnavailable("Pexels rejected PEXELS_API_KEY")
    if not r.ok:
        logger.warning(f"Pexels video search '{query}' failed: HTTP {r.status_code}")
        return []
    out = []
    for v in r.json().get("videos") or []:
        dur = float(v.get("duration") or 0)
        if dur < 10 or _looks_unsuitable(v):
            continue
        f = pick_file(v, width, height)
        if not f:
            continue
        user = (v.get("user") or {}).get("name") or "Pexels"
        out.append({"id": v.get("id"), "source": "pexels_video", "link": f["link"],
                    "width": f["width"], "height": f["height"],
                    "duration": dur, "page": v.get("url"), "image": v.get("image"),
                    "credit": f"Video by {user} on Pexels: {v.get('url')}",
                    "_score": (f["height"] >= height) * 100 + _match(query, v.get("url") or "") * 25
                              + min(dur, 90) - max(0.0, dur - 120) * 0.2})
    out.sort(key=lambda c: -c["_score"])
    return out


def search_pixabay(query: str, width: int, height: int, key: str, session=None, per_page: int = 40,
                    page: int = 1) -> list[dict]:
    """Candidate Pixabay video clips for *query*, best first."""
    if not key:
        return []
    import requests
    http = session or requests
    try:
        r = http.get(PIXABAY_VIDEO_URL, timeout=20,
                     params={"key": key, "q": query, "video_type": "film", "per_page": per_page,
                             "page": page, "safesearch": "true"})
    except Exception as exc:
        logger.warning(f"Pixabay search '{query}' error: {type(exc).__name__}")
        return []
    if not r.ok:
        logger.warning(f"Pixabay video search '{query}' failed: HTTP {r.status_code}")
        return []
    out = []
    for h_item in r.json().get("hits") or []:
        dur = float(h_item.get("duration") or 0)
        if dur < 10 or _looks_unsuitable(h_item):
            continue
        vids = h_item.get("videos") or {}
        # Pick best landscape rendition meeting resolution threshold
        cands = [v for v in vids.values()
                 if isinstance(v, dict) and v.get("url") and (v.get("width") or 0) >= (v.get("height") or 1)]
        if not cands:
            continue
        good = [v for v in cands if v["height"] >= height and v["width"] >= width]
        chosen = min(good, key=lambda v: v["width"] * v["height"]) if good else max(cands, key=lambda v: v["width"] * v["height"])
        if chosen["height"] < max(720, height * 0.66):
            continue
        pid = f"pb_{h_item.get('id')}"
        user = h_item.get("user") or "Pixabay"
        page = h_item.get("pageURL") or "https://pixabay.com/videos/"
        thumb = chosen.get("thumbnail") or h_item.get("userImageURL") or ""
        tags = str(h_item.get("tags") or "")
        out.append({"id": pid, "source": "pixabay_video", "link": chosen["url"],
                    "width": chosen["width"], "height": chosen["height"],
                    "duration": dur, "page": page, "image": thumb,
                    "credit": f"Video by {user} on Pixabay: {page}",
                    "_score": (chosen["height"] >= height) * 100 + _match(query, tags) * 25
                              + min(dur, 90) - max(0.0, dur - 120) * 0.2})
    out.sort(key=lambda c: -c["_score"])
    return out


def search_vault(vault_dir: Path, theme_key: str, query: str = "") -> list[dict]:
    """Local curated 4K footage vault: footage_library/<theme>/ and footage_library/all/."""
    if not vault_dir or not vault_dir.exists():
        return []
    folders = [vault_dir / theme_key, vault_dir / "all"]
    found: list[Path] = []
    for folder in folders:
        if folder.exists():
            found.extend(sorted(p for p in folder.rglob("*") if p.suffix.lower() in VIDEO_EXTS and p.is_file()))
    out = []
    for p in found:
        dur = probe_duration(p)
        if dur < 8:
            continue
        score = 130.0 + (_match(query, p.stem) * 30.0 if query else 0.0)
        out.append({
            "id": f"vault_{p.stem}", "source": "local_vault", "local_path": str(p),
            "link": "", "width": 0, "height": 0, "duration": dur, "page": "", "image": "",
            "credit": f"Original footage ({p.stem})", "_score": score,
        })
    out.sort(key=lambda c: -c["_score"])
    return out


# ── preview inspection + Claude Vision QA ───────────────────────────────────────

_PREVIEWS: dict[tuple, bytes] = {}   # preview pictures fetched in this run (each is needed several times)


def _fetch_preview_bytes(image_url: str | None, session=None) -> bytes | None:
    if not image_url:
        return None
    key = (id(session), image_url)
    if key in _PREVIEWS:
        return _PREVIEWS[key]
    import requests
    try:
        r = (session or requests).get(image_url, timeout=15)
        raw = r.content if r.ok and r.content else None
    except Exception:
        return None
    if isinstance(raw, (bytes, bytearray)) and raw:
        if len(_PREVIEWS) > 120:
            _PREVIEWS.clear()
        _PREVIEWS[key] = bytes(raw)
    return raw


def preview_hash(raw: bytes | None) -> int | None:
    """64-bit difference hash of a picture: near-identical shots (the same lake filmed twice, a re-upload,
    a re-crop) get fingerprints a few bits apart. None when the picture cannot be read."""
    if not raw:
        return None
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(raw)).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    except Exception:
        return None
    px = list(img.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def looks_like(h: int | None, others) -> bool:
    """True when fingerprint *h* is within SIMILAR_BITS of any of *others*."""
    if h is None:
        return False
    return any(o is not None and bin(int(h) ^ int(o)).count("1") < SIMILAR_BITS for o in others)


def too_dark(image_url: str | None, session=None, min_mean: float = 14.0) -> bool:
    """True when the clip's preview picture is nearly black (e.g. specks of snow on black)."""
    raw = _fetch_preview_bytes(image_url, session)
    if not raw:
        return False
    from PIL import Image, ImageStat
    try:
        img = Image.open(io.BytesIO(raw)).convert("L").resize((160, 90))
        return ImageStat.Stat(img).mean[0] < min_mean
    except Exception:
        return False


MOOD_FLOOR = {"night": 24.0, "warm_indoor": 28.0, "dusk": 32.0, "mystical": 32.0}   # darkest usable picture
MOOD_CEILING = {"night": 95.0}                 # brighter than this, a "night" clip is really daytime
MOOD_TARGET = {"night": 58.0, "warm_indoor": 72.0, "dusk": 88.0, "mystical": 75.0}


def mood_floor(mood: str) -> float:
    """Lowest mean brightness (0..255) a picture of this mood may have."""
    return MOOD_FLOOR.get(mood, 44.0)


def frame_metrics(img: "Image.Image", width: int = 640) -> dict:
    """
    Brightness, contrast, detail, grain in the shadows and colour of one picture.
    Measured on a copy resized to *width* pixels, so previews and full-size frames give
    comparable numbers.
    """
    import numpy as np
    from PIL import Image, ImageFilter
    w = max(160, int(width))
    small = img.convert("RGB").resize((w, max(1, round(img.height * w / img.width))), Image.LANCZOS)
    gray = small.convert("L")
    g = np.asarray(gray, dtype=np.float32)
    edges = np.asarray(gray.filter(ImageFilter.FIND_EDGES), dtype=np.float32)
    dark = g < 62
    r, gr, b = (np.asarray(c, dtype=np.float32) for c in small.split())
    rg, yb = r - gr, 0.5 * (r + gr) - b
    return {
        "mean": float(g.mean()),                      # 0..255
        "std": float(g.std()),
        "detail": float(edges.mean()),                # near 0: empty sky or soft picture; over 3: rich texture
        "grain": float((edges[dark] > 16).mean()) if dark.mean() > 0.02 else 0.0,   # noise in the shadows
        "colour": float(np.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * np.hypot(rg.mean(), yb.mean())),
        "red": float(r.mean()),
        "blue": float(b.mean()),
    }


def picture_problem(m: dict, mood: str) -> str:
    """Why a picture is not good enough for the video ('' when it is good enough)."""
    mean, std = m["mean"], m["std"]
    # A fire, a lantern or a moon in a dark picture is fine: strong contrast allows a lower mean.
    floor = mood_floor(mood) - min(6.0, max(0.0, std - 40.0) / 4.0)
    if mean < floor:
        return f"too dark (brightness {mean:.0f}, at least {floor:.0f})"
    if mean > MOOD_CEILING.get(mood, 999.0):
        return f"too bright/daytime for {mood} mood (brightness {mean:.0f})"
    if mood == "warm_indoor" and mean > 110.0 and m["blue"] > m["red"] + 5.0:
        return "cold bright outdoor shot for warm indoor mood"
    if std < 10.0:
        return f"flat/empty frame (contrast {std:.1f})"
    if m["grain"] > 0.30:
        return f"grainy shadows (grain {m['grain']:.2f})"
    if m["detail"] < 0.3:
        return "no detail (soft or empty picture)"
    return ""


def inspect_preview_bytes(raw: bytes, mood: str = "day") -> tuple[bool, float, str]:
    """
    Fast local visual QA on preview image bytes.
    Returns (ok, heuristic_score 0..10, reason).
    Catches nearly black and grainy frames, harsh bright daytime frames on night/warm-indoor themes
    and empty or soft pictures.
    """
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        return True, 5.0, "unreadable preview"
    m = frame_metrics(img)
    problem = picture_problem(m, mood)
    if problem:
        return False, 1.5 if "dark" in problem else 3.0, problem
    # Score 5..8.5 from how close the exposure is to the mood's ideal, plus healthy tonal contrast
    target = MOOD_TARGET.get(mood, 110.0)
    score = max(4.0, min(8.5, 8.2 - abs(m["mean"] - target) / 35.0 + min(m["std"], 65.0) / 80.0))
    return True, round(score, 2), "ok"


VISION_MIN_SCORE = 7.0          # a clip must look genuinely good, not merely acceptable
MAX_VISION_CHECKS_PER_SHOT = 18  # stop looking at new candidates after this many checks for one shot


def vision_verify_preview(raw: bytes, query: str, theme_label: str, mood: str,
                          s=None) -> tuple[bool, float, str]:
    """
    Use Claude Vision to verify a candidate stock clip preview before downloading.
    Rejects signs, billboards, text, QR codes, people, vehicles, watermarks, and off-mood lighting.
    Falls back to (True, heuristic_score, reason) when Vision API is disabled or unavailable.
    """
    ok_local, h_score, h_reason = inspect_preview_bytes(raw, mood=mood)
    if not ok_local:
        return False, h_score, h_reason
    if s is not None and not getattr(s, "vision_verify", True):
        return True, h_score, "vision_disabled"
    try:
        import ai_guard
        if not ai_guard.check("meditation_vision")[0]:
            return True, h_score, "vision_switched_off"
    except Exception:
        pass
    try:
        from meditation.director import claude_status
        c_ok, _ = claude_status(s)
    except Exception:
        c_ok = False
    if not c_ok:
        return True, h_score, "vision_skipped"
    try:
        import anthropic
        from config import ANTHROPIC_API_KEY
        from PIL import Image
        # Resize to compact JPEG (<= 512px wide) so Vision verification is fast & pennies per video.
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        if im.width > 512:
            im = im.resize((512, max(1, int(im.height * 512 / im.width))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        schema = {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "score": {"type": "number"},
                "has_text_or_sign": {"type": "boolean"},
                "has_people_or_vehicles": {"type": "boolean"},
                "matches_mood": {"type": "boolean"},
                "reason": {"type": "string"},
            },
            "required": ["ok", "score", "has_text_or_sign", "has_people_or_vehicles", "matches_mood", "reason"],
            "additionalProperties": False,
        }
        prompt = (
            f"Evaluate this video thumbnail for a premium faceless YouTube relaxation video.\n"
            f"Theme: {theme_label} | Expected lighting/mood: {mood} | Search query: '{query}'.\n"
            "Reject (ok=false) if ANY of the following are true:\n"
            "1. Visible text, signs, billboards, banners, logos, QR codes, or watermarks.\n"
            "2. Prominent people, faces, cars, snowmobiles, or busy city traffic.\n"
            "3. Wrong time of day or mood (e.g. bright harsh daytime when mood is 'night' or 'warm_indoor').\n"
            "4. Subject clearly does not match the query or looks amateur/cluttered.\n"
            "5. The picture is dull or of poor technical quality: grainy/noisy low-light footage, blurry or\n"
            "   soft focus, a hazy or smoggy sky, flat grey light, a washed-out or muddy picture.\n"
            "6. Urban clutter: buildings, roads, tyre tracks, litter, power lines, fences, benches.\n"
            "7. Almost black with only a few small lights.\n"
            "Score 0-10 for how beautiful it would look as a 4K cinematic relaxation scene that could also\n"
            "be the video's thumbnail: 8-10 = breathtaking, clean, rich, professional; 6-7 = pleasant but\n"
            "ordinary; below 6 = weak. Answer JSON only."
        )
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        # Prefer fast Haiku for vision screening; fall back to configured model if needed.
        model = os.environ.get("MEDITATION_VISION_MODEL", "").strip() or "claude-haiku-4-5"
        resp = client.beta.messages.create(
            model=model, max_tokens=256,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                {"type": "text", "text": prompt},
            ]}],
        )
        try:                                            # this check used to cost money without a record
            from cost_tracker import log_usage
            log_usage("meditation_vision", resp.model, resp.usage.input_tokens, resp.usage.output_tokens)
        except Exception:
            pass
        texts = [b.text for b in resp.content if b.type == "text" and b.text.strip()]
        if not texts:
            return True, h_score, "vision_empty"
        ans = json.loads(texts[-1])
        hard_fail = bool(ans.get("has_text_or_sign")) or bool(ans.get("has_people_or_vehicles")) or not bool(ans.get("matches_mood"))
        score = max(0.0, min(10.0, float(ans.get("score") or h_score)))
        passed = bool(ans.get("ok")) and not hard_fail and score >= VISION_MIN_SCORE
        return passed, round(score, 2), str(ans.get("reason") or ("ok" if passed else "rejected by vision"))
    except Exception as exc:
        logger.debug(f"Vision preview check skipped ({type(exc).__name__}: {exc})")
        return True, h_score, "vision_error_fallback"


def evaluate_candidate(cand: dict, query: str, theme: dict, s=None, session=None) -> tuple[bool, float, str]:
    """Run local + Vision QA on a candidate clip before downloading."""
    mood = str((theme or {}).get("mood") or "day")
    label = str((theme or {}).get("brief") or (theme or {}).get("label") or "Meditation")
    if cand.get("local_path"):
        return True, 9.0, "local_vault"
    img_url = cand.get("image")
    if not img_url:
        return True, 6.0, "no_preview"
    # Backwards-compat hook: honour monkeypatched too_dark() in tests.
    if too_dark(img_url, session):
        return False, 1.0, "too_dark"
    raw = _fetch_preview_bytes(img_url, session)
    if not raw:
        return True, 6.0, "preview_unavailable"
    return vision_verify_preview(raw, query, label, mood, s=s)


def download(url: str, dest: Path, session=None) -> Path:
    import requests
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    http = session or requests
    with http.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(part, "wb") as fh:
            for chunk in r.iter_content(1024 * 1024):
                fh.write(chunk)
    part.replace(dest)
    return dest


def save_hero_frame(choice: dict, dest: Path, session, mood: str) -> bool:
    """
    Store the frame that was approved for a clip next to its still ("<still>.hero.jpg") so the
    thumbnail can use it. Stock sites serve this frame larger than a preview. False when there is none.
    """
    url = str(choice.get("image") or "")
    if not url or dest.exists():
        return False
    try:
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
        from PIL import Image
        parts = urlsplit(url)
        if parts.hostname and parts.hostname.endswith("pexels.com"):
            query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("fit", "h", "w")]
            parts = parts._replace(query=urlencode(query + [("fit", "crop"), ("h", "1080"), ("w", "1920")]))
            url = urlunsplit(parts)
        raw = _fetch_preview_bytes(url, session)
        if not raw:
            return False
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        if img.width < 960 or picture_problem(frame_metrics(img), mood):
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        img.save(dest, "JPEG", quality=92)
        return True
    except Exception:
        return False


def clip_frame(path: Path, at_share: float = 0.4, width: int = 1280) -> "Image.Image | None":
    """One frame of a video file, shrunk to *width* pixels (None when it cannot be read)."""
    from PIL import Image
    from config import FFMPEG_EXE
    try:
        dur = probe_duration(path)
        at = max(0.5, dur * at_share) if dur else 1.0
        proc = subprocess.run(
            [FFMPEG_EXE, "-v", "error", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1",
             "-vf", f"scale={width}:-2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True, timeout=60,
        )
        raw = proc.stdout
        if len(raw) < width * 2 * 3:
            return None
        h = len(raw) // (width * 3)
        return Image.frombytes("RGB", (width, h), raw[: width * h * 3])
    except Exception:
        return None


def clip_problem(path: Path, mood: str) -> str:
    """Why the real clip is not good enough ('' when it is): too dark, grainy or without detail."""
    if not path.exists():
        return ""
    img = clip_frame(path)
    if img is None:
        return ""
    return picture_problem(frame_metrics(img), mood)


# ── preparing loops ─────────────────────────────────────────────────────────────

def probe_duration(path: Path) -> float:
    from config import FFPROBE_EXE
    out = subprocess.run([FFPROBE_EXE, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True)
    try:
        return float(json.loads(out.stdout or "{}").get("format", {}).get("duration") or 0)
    except ValueError:
        return 0.0


def clip_is_calm(path: Path, max_diff: float = 34.0) -> bool:
    """
    Quick motion/cut check on a downloaded clip.
    Extracts 6 tiny grayscale frames and rejects clips with harsh scene cuts or erratic motion.
    """
    from config import FFMPEG_EXE
    try:
        dur = probe_duration(path)
        if dur < 6:
            return False
        proc = subprocess.run(
            [FFMPEG_EXE, "-hide_banner", "-loglevel", "error", "-i", str(path),
             "-vf", f"fps={6 / min(dur, 20.0):.3f},scale=64:36,format=gray",
             "-frames:v", "6", "-f", "rawvideo", "-"],
            capture_output=True, timeout=20,
        )
        buf = proc.stdout
        frame_bytes = 64 * 36
        n = len(buf) // frame_bytes
        if n < 3:
            return True
        import numpy as np
        frames = np.frombuffer(buf[:n * frame_bytes], dtype=np.uint8).reshape(n, frame_bytes).astype(np.float32)
        diffs = np.mean(np.abs(np.diff(frames, axis=0)), axis=1)
        return float(np.max(diffs)) <= max_diff
    except Exception:
        return True


def exposure_filter(mean: float | None, mood: str | None) -> str:
    """A gentle gamma that brings a clip's brightness toward its mood's target, so the clips of one
    video match each other (no clip noticeably darker or brighter than the rest). Empty when the clip
    is already close or its brightness is unknown."""
    if not mean or not mood or mood not in MOOD_TARGET or mean <= 4:
        return ""
    target = MOOD_TARGET[mood]
    if abs(mean - target) < target * 0.12:
        return ""
    gamma = max(0.8, min(1.25, math.log(mean / 255.0) / math.log(target / 255.0)))
    return f"eq=gamma={gamma:.3f}" if abs(gamma - 1.0) >= 0.02 else ""


def loop_filter(length: float, width: int, height: int, fps: int, xfade: float,
                grade: str | None = None, exposure: str = "") -> str:
    """
    Scale/crop to the frame, optionally apply cinematic color grading, then make the
    clip loop seamlessly: play [xfade, L] and cross-fade its last *xfade* seconds into
    [0, xfade] — the output ends exactly where it starts. Output length = L - xfade.
    """
    g = ",".join(f for f in (exposure, grade_filter(grade)) if f)
    g_part = f",{g}" if g else ""
    return (f"[0:v]trim=0:{length:.3f},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},fps={fps}{g_part},format=yuv420p,split[a][b];"
            f"[a]trim=start={xfade:.3f},setpts=PTS-STARTPTS[A];"
            f"[b]trim=0:{xfade:.3f},setpts=PTS-STARTPTS[B];"
            f"[A][B]xfade=transition=fade:duration={xfade:.3f}:offset={length - 2 * xfade:.3f},format=yuv420p[v]")


LOOP_SECONDS = 90.0             # of a clip's length used for its loop: more = less repetition, slower render


def prepare_loop(raw: Path, dest: Path, s, max_len: float = LOOP_SECONDS, xfade: float = 2.5,
                 grade: str | None = None, mood: str | None = None) -> float:
    """
    Turn a downloaded clip into a seamless loop at the video's size. Returns the loop length (s).
    Up to *max_len* seconds of the source are used: the longer the loop, the less it repeats.
    """
    from assemble import _ffmpeg
    length = min(probe_duration(raw), max_len)
    if length < 8:
        raise FootageUnavailable(f"{raw.name} is too short ({length:.1f}s)")
    xfade = min(xfade, length / 4)
    use_grade = grade if getattr(s, "color_grade", True) else None
    if not (dest.exists() and dest.stat().st_size > 0):
        crf = str(getattr(s, "video_crf", 18))
        maxrate = getattr(s, "effective_maxrate_mbps", 12.0)
        exposure = ""
        if mood and use_grade:                  # colour grading on: match the clips' brightness too
            frame = clip_frame(raw, 0.4, 320)
            exposure = exposure_filter(frame_metrics(frame, 320)["mean"] if frame is not None else None, mood)
        _ffmpeg("-i", str(raw), "-filter_complex",
                loop_filter(length, s.width, s.height, s.fps, xfade, grade=use_grade, exposure=exposure),
                "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", crf,
                "-maxrate", f"{maxrate * 1.4:.1f}M", "-bufsize", f"{maxrate * 2.8:.1f}M",
                "-pix_fmt", "yuv420p", "-r", str(s.fps), str(dest))
    return length - xfade


def still(clip: Path, dest: Path, at: float) -> Path:
    """One full-resolution frame of *clip* (for the thumbnail and the dashboard preview)."""
    from assemble import _ffmpeg
    if not dest.exists():
        _ffmpeg("-ss", f"{at:.2f}", "-i", str(clip), "-frames:v", "1", "-q:v", "2", str(dest))
    return dest


# ── per-video entry point ──────────────────────────────────────────────────────

USED_FILE = Path(__file__).resolve().parent.parent / "data" / "meditation_footage_used.json"


def load_used() -> dict:
    """{"ids": [clip ids used by earlier videos], "queries": [...], "rejected": [unusable ids]} — newest last."""
    try:
        data = json.loads(USED_FILE.read_text(encoding="utf-8"))
        return {"ids": list(data.get("ids") or []), "queries": list(data.get("queries") or []),
                "rejected": list(data.get("rejected") or []), "hashes": list(data.get("hashes") or [])}
    except (OSError, ValueError):
        return {"ids": [], "queries": [], "rejected": [], "hashes": []}


def remember_used(ids: list, queries: list[str], keep: int = 600, rejected: list | None = None,
                  hashes: list | None = None) -> None:
    from jsonio import atomic_write_json
    data = load_used()
    data["hashes"] = (data["hashes"] + [h for h in hashes or [] if h is not None and h not in data["hashes"]])[-keep:]
    data["ids"] = (data["ids"] + [i for i in ids if i not in data["ids"]])[-keep:]
    data["queries"] = (data["queries"] + queries)[-60:]
    old_rejected = list(data.get("rejected") or [])
    fresh = []
    for i in rejected or []:
        if i not in old_rejected and i not in fresh:
            fresh.append(i)
    data["rejected"] = (old_rejected + fresh)[-keep:]
    try:
        atomic_write_json(USED_FILE, data)
    except OSError as exc:
        logger.debug(f"could not save used footage: {exc}")


def describe_choice(c: dict) -> str:
    """Short truthful description of a chosen clip: the stock page's own title
    ("glowing lanterns in falling snow at night"), else the search that found it."""
    page = str(c.get("page") or "").rstrip("/")
    slug = page.rsplit("/", 1)[-1] if "/video/" in page else ""
    words = [w for w in re.split(r"[-_]+", slug) if w and not w.isdigit()]
    return " ".join(words) if len(words) >= 2 else str(c.get("query") or "").strip()


def chosen_descriptions(work: Path) -> list[str]:
    """What the clips chosen for this video (work/footage/choices.json) show, in shot order."""
    try:
        data = json.loads((work / "footage" / "choices.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    keys = sorted((k for k in data if str(k).isdigit() and isinstance(data[k], dict)), key=int)
    return list(dict.fromkeys(d for d in (describe_choice(data[k]) for k in keys) if d))


def scene_queries(scene: dict, theme: dict, rng=None) -> list[str]:
    """Claude's query first, then THIS theme's own footage ideas (shuffled per video), then fallbacks."""
    qs = []
    if scene.get("footage_query"):
        qs.append(str(scene["footage_query"]).strip())
    ideas = list(theme.get("footage") or [])
    (rng or random).shuffle(ideas)
    qs += ideas
    qs += list(theme.get("image_queries") or [])
    if not theme.get("footage"):                 # only themes without their own pool borrow scene defaults
        qs += SCENE_QUERIES.get(scene.get("scene", ""), [])
    seen, out = set(), []
    for q in qs:
        k = q.lower()
        if q and k not in seen:
            seen.add(k)
            out.append(q)
    return out


def _search_all_sources(query: str, width: int, height: int, pexels_key: str, pb_key: str,
                        vault_dir: Path | None, theme_key: str, session=None, page: int = 1) -> list[dict]:
    """Combine local vault + Pexels + Pixabay candidates for *query*, sorted by score."""
    cands: list[dict] = []
    if vault_dir:
        cands.extend(search_vault(vault_dir, theme_key, query))
    if pexels_key:
        cands.extend(_paged(search, query, width, height, pexels_key, session, page))
    if pb_key:
        cands.extend(_paged(search_pixabay, query, width, height, pb_key, session, page))
    cands.sort(key=lambda c: -float(c.get("_score", 0)))
    return cands


def _paged(fn, query: str, width: int, height: int, key: str, session, page: int) -> list[dict]:
    """Call a search with its page number (a stand-in without a *page* parameter is called without it)."""
    import inspect
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(query, width, height, key, session)
    if "page" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(query, width, height, key, session, page=page)
    return fn(query, width, height, key, session)


def clips_wanted(plan: dict, s) -> int:
    """
    How many different clips this video needs: the number chosen in the settings
    ("scenic_clips_count"), but never fewer than the plan's scenes. Without a valid setting
    (4–40) the plan's scenes are used as they are.
    """
    scenes = len(plan.get("scenes") or [])
    if plan.get("format_style") == "ambient_room":     # one hero setting: only the first clip is shown
        return 1
    want = int(getattr(s, "scenic_clips_count", 0) or 0)
    if not 4 <= want <= 40:
        return max(1, scenes)
    return max(scenes, want)


def _shots(scenes: list[dict], n: int) -> list[tuple[int, int]]:
    """
    (scene index, search pass) for every shot of the video. The scenes keep their order and their
    share of the running time (the chapter list in the video description stays true); a scene that
    gets several shots is filmed from the later pages of its searches.
    """
    if not scenes:
        return []
    base, extra = divmod(max(n, len(scenes)), len(scenes))
    return [(si, k) for si in range(len(scenes)) for k in range(base + (1 if si < extra else 0))]


class _Reject(Exception):
    """A downloaded clip turned out to be unusable. *permanent* clips are remembered as unusable."""

    def __init__(self, reason: str, permanent: bool = False):
        super().__init__(reason)
        self.permanent = permanent


def collect_footage(plan: dict, theme: dict, work: Path, s, check_stop=None, seed: str = "",
                    theme_key: str = "") -> FootageResult:
    """
    Download + loop a new verified real clip for every shot of *plan*. Raises FootageUnavailable when
    none fit.

    - The number of different clips is the one chosen in the settings (see clips_wanted).
    - A stock clip used by an earlier video is never used again, and no clip appears twice in one
      video. (A clip from a local footage library may return when that library is the only source.)
    - A clip must pass a strict beauty check (VISION_MIN_SCORE); a merely acceptable clip is used only
      when a shot finds nothing better.
    - Every clip is checked again after it is downloaded (darkness, grain, detail, shaky footage),
      because a clip's preview can be a brighter frame than the clip itself.
    - Longer clips get more time on screen, so all clips repeat about as often.
    """
    import requests
    from PIL import Image
    key = api_key()
    pb_key = pixabay_api_key()
    vault_dir = getattr(s, "footage_vault_path", None)
    has_vault = bool(vault_dir and vault_dir.exists() and any(vault_dir.rglob("*.mp4")))
    if not key and not pb_key and not has_vault:
        raise FootageUnavailable("PEXELS_API_KEY is not set — add it in Settings (or add clips to footage_library/)")
    fdir = work / "footage"
    fdir.mkdir(parents=True, exist_ok=True)
    cache_file = fdir / "choices.json"
    try:
        cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    except ValueError:
        cache = {}
    if not isinstance(cache, dict):
        cache = {}

    def save() -> None:
        cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")

    def chosen() -> list[dict]:
        return [c for k, c in cache.items() if not str(k).startswith("_") and isinstance(c, dict)]

    session = requests.Session()
    rng = random.Random(seed or str(work))
    used = load_used()
    vault_only = bool(has_vault and not key and not pb_key)
    banned: set = set(used["ids"]) | set(used.get("rejected") or []) | {c.get("id") for c in chosen()}
    banned |= set(cache.get("_rejected") or [])
    # fingerprints of every clip earlier videos showed, and of the clips this video already has
    seen_hashes: list = list(used.get("hashes") or []) + [c.get("phash") for c in chosen() if c.get("phash")]
    refused: dict = {}                                   # clip id -> how often a check refused it in this run
    pages: dict[tuple[str, int], list[dict]] = {}        # search results fetched in this run
    verdicts: dict[tuple, tuple[bool, float, str]] = {}  # vision results of this run
    rejected: list = []                                  # clips that are unusable for every video
    grade = (theme or {}).get("color_grade") if getattr(s, "color_grade", True) else None
    mood = str((theme or {}).get("mood") or "day")
    scenes = plan.get("scenes") or []
    shots = _shots(scenes, clips_wanted(plan, s))
    res = FootageResult(clips=[])
    taken: list[dict] = []                               # the shots that got a clip, in video order

    def candidates(q: str, page: int) -> list[dict]:
        if (q, page) not in pages:
            pages[(q, page)] = _search_all_sources(q, s.width, s.height, key, pb_key, vault_dir, theme_key,
                                                   session, page=page)
        return pages[(q, page)]

    def check(c: dict, q: str) -> tuple[bool, float, str]:
        k = (c["id"], q)
        if k not in verdicts:
            verdicts[k] = evaluate_candidate(c, q, theme or {}, s=s, session=session)
        return verdicts[k]

    def pick(sc: dict, first_page: int) -> dict | None:
        """Search, verify and choose one clip that was never used before (None when there is none).
        The scene's own main query comes first, so the shots of one scene show the same kind of place."""
        qs = scene_queries(sc, theme or {}, rng)
        good: list[tuple[float, dict]] = []       # beautiful clips
        reserve: list[tuple[float, dict]] = []    # acceptable clips: only used when nothing better is found
        checks = 0
        for page in range(first_page, first_page + 3):
            for n, q in enumerate(qs[:8]):
                try:
                    cands = candidates(q, page)
                except FootageUnavailable:
                    raise
                except Exception as exc:
                    logger.warning(f"Footage search '{q}' failed: {type(exc).__name__}")
                    continue
                fresh = [c for c in cands
                         if (c["id"] not in banned and refused.get(c["id"], 0) < 2)
                         or (vault_only and c.get("local_path"))]
                found = 0
                for c in fresh[: 8 if n == 0 else 5]:
                    ok, vscore, reason = check(c, q)
                    checks += 1
                    if not ok:
                        refused[c["id"]] = refused.get(c["id"], 0) + 1
                        logger.info(f"Footage skipped ({c.get('id')} for '{q}'): {reason}")
                        continue
                    h = preview_hash(_fetch_preview_bytes(c.get("image"), session)) if c.get("image") else None
                    if looks_like(h, seen_hashes):
                        refused[c["id"]] = refused.get(c["id"], 0) + 2
                        logger.info(f"Footage skipped ({c.get('id')} for '{q}'): looks like a clip already used")
                        continue
                    item = dict(c, query=q, vision_score=vscore, vision_reason=reason, phash=h)
                    (good if vscore >= VISION_MIN_SCORE else reserve).append((vscore, item))
                    if vscore >= VISION_MIN_SCORE:
                        found += 1
                    if found >= 3:
                        break
                if good:
                    break
            if good or checks >= MAX_VISION_CHECKS_PER_SHOT:
                break
        pool = good or reserve
        if not pool:
            return None
        # a clip at the video's full resolution (true 4K for a 4K video) beats an upscaled one
        native = [it for it in pool if it[1].get("local_path") or int(it[1].get("height") or 0) >= s.height]
        pool = native or pool
        pool.sort(key=lambda item: (-item[0], -float(item[1].get("duration") or 0)))
        best = pool[0][0]
        return rng.choice([c for score, c in pool if score >= best - 0.7])

    def drop(i: int, choice: dict, reason: str, permanent: bool) -> None:
        """Forget a clip that turned out to be unusable and remove its files."""
        logger.info(f"Footage {i + 1}: rejected clip {choice.get('id')} ({reason})")
        cache.pop(str(i), None)
        refused[choice.get("id")] = refused.get(choice.get("id"), 0) + 2
        cache["_rejected"] = sorted({*[str(x) for x in (cache.get("_rejected") or [])], str(choice.get("id"))})
        save()
        if permanent:
            rejected.append(choice.get("id"))
        stem = f"{i:02d}_loop_{s.width}x{s.height}"
        for f in (fdir / f"{i:02d}_raw_{choice.get('id')}.mp4", fdir / f"{stem}.mp4", fdir / f"{stem}.jpg"):
            f.unlink(missing_ok=True)

    for i, (si, pass_no) in enumerate(shots):
        sc = scenes[si]
        loop = fdir / f"{i:02d}_loop_{s.width}x{s.height}.mp4"
        prev = loop.with_suffix(".jpg")
        done = False
        for attempt in range(3):
            if check_stop:
                check_stop("while collecting footage")
            choice = cache.get(str(i))
            if not isinstance(choice, dict):
                choice = pick(sc, 1 + pass_no)
                if not choice:
                    logger.info(f"Footage {i + 1}/{len(shots)}: no new clip found for "
                                f"'{sc.get('scene')}' — shot skipped")
                    break
                cache[str(i)] = choice = {k: v for k, v in choice.items() if not k.startswith("_")}
                save()
            banned.add(choice["id"])
            if choice.get("phash") is not None:
                seen_hashes.append(choice["phash"])
            stock = not choice.get("local_path")
            raw = Path(choice["local_path"]) if not stock else (fdir / f"{i:02d}_raw_{choice['id']}.mp4")
            length = 0.0
            try:
                if stock:
                    download(choice["link"], raw, session)
                if stock and raw.exists() and raw.stat().st_size > 0:
                    problem = clip_problem(raw, mood)
                    if problem:
                        raise _Reject(problem, permanent=not problem.startswith("too dark"))
                    if getattr(s, "vision_verify", True) and not clip_is_calm(raw):
                        raise _Reject("shaky footage or fast scene cuts", permanent=True)
                logger.info(
                    f"Footage {i + 1}/{len(shots)}: '{choice['query']}' -> "
                    f"{choice.get('width')}x{choice.get('height')}, {choice.get('duration', 0):.0f}s "
                    f"(score={choice.get('vision_score', '?')})"
                )
                try:
                    length = (prepare_loop(raw, loop, s, grade=grade, mood=mood) if grade
                              else prepare_loop(raw, loop, s))
                except TypeError:                      # a stand-in without the grade parameter
                    length = prepare_loop(raw, loop, s)
            except _Reject as exc:
                drop(i, choice, str(exc), permanent=exc.permanent)
                continue
            except Exception as exc:
                logger.warning(f"Footage {i + 1} failed ({type(exc).__name__}: {exc}) — trying another clip")
                drop(i, choice, f"{type(exc).__name__}: {exc}", permanent=False)
                continue
            # 3D camera move (depth parallax) on still-camera clips, up to parallax_max_clips per video
            if getattr(s, "parallax_3d", "off") in ("auto", "all"):
                from meditation import parallax
                known = loop.with_suffix(".3d.json").exists()
                if known or parallax.applied_count(fdir) < int(getattr(s, "parallax_max_clips", 6) or 0):
                    info = parallax.apply(loop, s, length, check_stop,
                                          frame_source=raw if raw.exists() else None)
                    if info is not None:
                        choice["parallax"] = bool(info.get("applied"))
                        if str(i) in cache:
                            cache[str(i)]["parallax"] = choice["parallax"]
                            save()
                        if prev.exists() and info.get("applied") and not known:
                            prev.unlink()
            still(loop, prev, at=min(4.0, length / 3))
            # the finished loop (with its colour grade) must still be a picture, not a black frame
            graded = None
            if prev.exists():
                try:
                    graded = frame_metrics(Image.open(prev).convert("RGB"))
                except Exception:
                    graded = None
            if graded is not None and graded["mean"] < mood_floor(mood) * 0.8:
                drop(i, choice, f"too dark after grading (brightness {graded['mean']:.0f})", permanent=False)
                continue
            done = True
            break
        if done:
            if stock:                       # the frame that was approved for this clip, for the thumbnail
                save_hero_frame(choice, prev.with_name(f"{prev.stem}.hero{prev.suffix}"), session, mood)
            taken.append({"scene": si, "loop": loop, "length": max(1.0, length), "choice": choice})

    for t in taken:
        loop, choice = t["loop"], t["choice"]
        res.clips.append((loop, t["length"]))
        res.previews.append(loop.with_suffix(".jpg"))
        res.credits.append(choice["credit"])
        res.queries.append(choice["query"])
        res.parallax += bool(choice.get("parallax"))
        res.scores[loop.with_suffix(".jpg").name] = float(choice.get("vision_score") or 6.0)
        src_name = choice.get("source") or "pexels_video"
        if src_name not in res.sources:
            res.sources.append(src_name)
    if taken:
        # time on screen: each scene keeps the running time it was planned with and shares it between
        # its own shots in proportion to the loop lengths, so every clip repeats about as often
        share = [float(sc.get("seconds") or 0) for sc in scenes]
        if sum(share) <= 0:
            share = [1.0 for _ in scenes]
        for si in {t["scene"] for t in taken}:
            mine = [k for k, t in enumerate(taken) if t["scene"] == si]
            weight = sum(taken[k]["length"] for k in mine)
            for k in mine:
                res.clips[k] = (res.clips[k][0], share[si] * taken[k]["length"] / weight)
        remember_used([t["choice"].get("id") for t in taken], res.queries, rejected=rejected,
                      hashes=[t["choice"].get("phash") for t in taken])
    if len(res.clips) < 1:
        raise FootageUnavailable("no new, good enough real footage was found for this video's scenes")
    if len(res.clips) == 1 and len(shots) > 1:
        res.clips.append(res.clips[0])
    return res
