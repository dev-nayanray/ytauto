"""
Real filmed footage for meditation videos (visual_mode = "footage").

Sources (combined automatically):
  1. Local 4K footage vault (footage_library/<theme>/ or footage_library/all/)
  2. Pexels Video API (PEXELS_API_KEY)
  3. Pixabay Video API (PIXABAY_API_KEY, optional)

Quality gates before a clip enters a video:
  - URL/tag filter (no people, traffic, logos, text)
  - Local frame inspection (rejects pitch-black clips AND bright daytime clips on night themes)
  - Claude Vision preview verification (when vision_verify=True and ANTHROPIC_API_KEY is set):
    explicitly rejects signs, billboards, QR codes, people, vehicles, watermarks, or off-mood shots
  - Unified cinematic color grading per theme (applied in-line with seamless looping)
  - Clip deduplication across videos via data/meditation_footage_used.json
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import random
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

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
# Clips showing these are a poor fit for faceless calm videos.
_BAD_WORDS = (
    "woman", "man ", "people", "person", "girl", "boy", "couple", "selfie", "dance",
    "party", "traffic", "city street", "car ", "text", "logo", "sign", "billboard",
    "banner", "advertisement", "snowmobile", "tourist", "crowd", "wedding", "fitness",
)

# Unified cinematic FFmpeg color grading filters per theme profile.
COLOR_GRADES: dict[str, str] = {
    "cozy_warm": (
        "eq=contrast=1.08:brightness=-0.04:saturation=1.10:gamma=0.95,"
        "colorbalance=rs=0.05:gs=0.01:bs=-0.05:rm=0.04:bm=-0.04,"
        "vignette=PI/5"
    ),
    "rain_moody": (
        "eq=contrast=1.10:brightness=-0.08:saturation=0.88:gamma=0.90,"
        "colorbalance=rs=-0.04:gs=0.01:bs=0.06:rm=-0.02:bm=0.05,"
        "vignette=PI/4.5"
    ),
    "storm_blue": (
        "eq=contrast=1.14:brightness=-0.10:saturation=0.82:gamma=0.88,"
        "colorbalance=rs=-0.06:gs=-0.01:bs=0.08:rm=-0.04:bm=0.06,"
        "vignette=PI/4.2"
    ),
    "night_indigo": (
        "eq=contrast=1.12:brightness=-0.07:saturation=0.95:gamma=0.92,"
        "colorbalance=rs=-0.04:gs=-0.01:bs=0.07:rm=-0.02:bm=0.05,"
        "vignette=PI/4.5"
    ),
    "twilight_teal": (
        "eq=contrast=1.07:brightness=-0.03:saturation=1.08:gamma=0.96,"
        "colorbalance=rs=-0.03:gs=0.02:bs=0.05:rh=0.03:bh=-0.02,"
        "vignette=PI/5.5"
    ),
    "cinematic_nature": (
        "eq=contrast=1.06:brightness=-0.01:saturation=1.12:gamma=0.98,"
        "colorbalance=rs=-0.01:gs=0.01:bs=0.02:rh=0.02:gh=0.01,"
        "vignette=PI/6.5"
    ),
    "forest_emerald": (
        "eq=contrast=1.07:brightness=-0.03:saturation=1.06:gamma=0.96,"
        "colorbalance=rs=-0.03:gs=0.04:bs=0.01:rm=-0.02:gm=0.03,"
        "vignette=PI/5.5"
    ),
    "golden_hour": (
        "eq=contrast=1.06:brightness=-0.02:saturation=1.10:gamma=0.97,"
        "colorbalance=rs=0.04:gs=0.02:bs=-0.04:rh=0.05:gh=0.02:bh=-0.03,"
        "vignette=PI/5.5"
    ),
    "sacred_night": (
        "eq=contrast=1.10:brightness=-0.08:saturation=0.92:gamma=0.90,"
        "colorbalance=rs=0.01:gs=0.01:bs=0.05:rh=0.04:gh=0.02:bh=-0.02,"
        "vignette=PI/4.5"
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
    slug = (video.get("url") or video.get("tags") or "").lower().replace("-", " ").replace(",", " ")
    return any(w in slug + " " for w in _BAD_WORDS)


def _match(query: str, text: str) -> float:
    """Share of the query's words found in the clip's description/tags/URL slug."""
    words = [w for w in query.lower().split() if len(w) > 2]
    slug = text.lower().replace("-", " ").replace(",", " ")
    return sum(w.rstrip("s") in slug for w in words) / max(1, len(words))


def search(query: str, width: int, height: int, key: str, session=None, per_page: int = 20) -> list[dict]:
    """Candidate Pexels clips for *query*, best first: [{id, link, width, height, duration, credit, page}]."""
    import requests
    http = session or requests
    r = http.get(SEARCH_URL, headers={"Authorization": key}, timeout=20,
                 params={"query": query, "orientation": "landscape", "per_page": per_page,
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
                              + min(dur, 60) - max(0.0, dur - 90) * 0.2})
    out.sort(key=lambda c: -c["_score"])
    return out


def search_pixabay(query: str, width: int, height: int, key: str, session=None, per_page: int = 20) -> list[dict]:
    """Candidate Pixabay video clips for *query*, best first."""
    if not key:
        return []
    import requests
    http = session or requests
    try:
        r = http.get(PIXABAY_VIDEO_URL, timeout=20,
                     params={"key": key, "q": query, "video_type": "film", "per_page": per_page,
                             "safesearch": "true"})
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
                              + min(dur, 60) - max(0.0, dur - 90) * 0.2})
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

def _fetch_preview_bytes(image_url: str | None, session=None) -> bytes | None:
    if not image_url:
        return None
    import requests
    try:
        r = (session or requests).get(image_url, timeout=15)
        return r.content if r.ok and r.content else None
    except Exception:
        return None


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


def inspect_preview_bytes(raw: bytes, mood: str = "day") -> tuple[bool, float, str]:
    """
    Fast local visual QA on preview image bytes.
    Returns (ok, heuristic_score 0..10, reason).
    Catches pitch-black frames and harsh bright daytime frames for night/warm-indoor themes.
    """
    from PIL import Image, ImageStat
    try:
        rgb = Image.open(io.BytesIO(raw)).convert("RGB").resize((160, 90))
    except Exception:
        return True, 5.0, "unreadable preview"
    gray = rgb.convert("L")
    st_g = ImageStat.Stat(gray)
    mean = st_g.mean[0]
    std = st_g.stddev[0]
    r_m, g_m, b_m = ImageStat.Stat(rgb).mean
    if mean < 14.0:
        return False, 1.0, f"too dark (mean={mean:.0f})"
    if mood == "night" and mean > 142.0:
        return False, 2.0, f"too bright/daytime for night mood (mean={mean:.0f})"
    if mood == "warm_indoor" and mean > 155.0 and b_m > r_m + 10.0:
        return False, 2.5, f"cold bright outdoor shot for warm indoor mood (mean={mean:.0f})"
    if std < 10.0:
        return False, 3.0, f"flat/empty frame (std={std:.1f})"
    # Score 5..8.5 based on mood-aligned exposure + healthy tonal contrast
    target = {"night": 58.0, "warm_indoor": 72.0, "dusk": 88.0, "mystical": 75.0}.get(mood, 110.0)
    dist = abs(mean - target)
    score = max(4.0, min(8.5, 8.2 - dist / 35.0 + min(std, 65.0) / 80.0))
    return True, round(score, 2), "ok"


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
            "Score 0-10 for visual beauty and suitability as a 4K cinematic relaxation scene. Answer JSON only."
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
        texts = [b.text for b in resp.content if b.type == "text" and b.text.strip()]
        if not texts:
            return True, h_score, "vision_empty"
        ans = json.loads(texts[-1])
        hard_fail = bool(ans.get("has_text_or_sign")) or bool(ans.get("has_people_or_vehicles")) or not bool(ans.get("matches_mood"))
        score = max(0.0, min(10.0, float(ans.get("score") or h_score)))
        passed = bool(ans.get("ok")) and not hard_fail and score >= 5.5
        return passed, round(score, 2), str(ans.get("reason") or ("ok" if passed else "rejected by vision"))
    except Exception as exc:
        logger.debug(f"Vision preview check skipped ({type(exc).__name__}: {exc})")
        return True, h_score, "vision_error_fallback"


def evaluate_candidate(cand: dict, query: str, theme: dict, s=None, session=None) -> tuple[bool, float, str]:
    """Run local + Vision QA on a candidate clip before downloading."""
    mood = str((theme or {}).get("mood") or "day")
    label = str((theme or {}).get("label") or "Meditation")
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


def loop_filter(length: float, width: int, height: int, fps: int, xfade: float,
                grade: str | None = None) -> str:
    """
    Scale/crop to the frame, optionally apply cinematic color grading, then make the
    clip loop seamlessly: play [xfade, L] and cross-fade its last *xfade* seconds into
    [0, xfade] — the output ends exactly where it starts. Output length = L - xfade.
    """
    g = grade_filter(grade)
    g_part = f",{g}" if g else ""
    return (f"[0:v]trim=0:{length:.3f},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},fps={fps}{g_part},format=yuv420p,split[a][b];"
            f"[a]trim=start={xfade:.3f},setpts=PTS-STARTPTS[A];"
            f"[b]trim=0:{xfade:.3f},setpts=PTS-STARTPTS[B];"
            f"[A][B]xfade=transition=fade:duration={xfade:.3f}:offset={length - 2 * xfade:.3f},format=yuv420p[v]")


def prepare_loop(raw: Path, dest: Path, s, max_len: float = 60.0, xfade: float = 2.5,
                 grade: str | None = None) -> float:
    """Turn a downloaded clip into a seamless loop at the video's size. Returns the loop length (s)."""
    from assemble import _ffmpeg
    length = min(probe_duration(raw), max_len)
    if length < 8:
        raise FootageUnavailable(f"{raw.name} is too short ({length:.1f}s)")
    xfade = min(xfade, length / 4)
    use_grade = grade if getattr(s, "color_grade", True) else None
    if not (dest.exists() and dest.stat().st_size > 0):
        crf = str(getattr(s, "video_crf", 18))
        maxrate = getattr(s, "effective_maxrate_mbps", 12.0)
        _ffmpeg("-i", str(raw), "-filter_complex",
                loop_filter(length, s.width, s.height, s.fps, xfade, grade=use_grade),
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
    """{"ids": [video ids used by earlier videos], "queries": [...]} — newest last."""
    try:
        data = json.loads(USED_FILE.read_text(encoding="utf-8"))
        return {"ids": list(data.get("ids") or []), "queries": list(data.get("queries") or [])}
    except (OSError, ValueError):
        return {"ids": [], "queries": []}


def remember_used(ids: list, queries: list[str], keep: int = 600) -> None:
    from jsonio import atomic_write_json
    data = load_used()
    data["ids"] = (data["ids"] + [i for i in ids if i not in data["ids"]])[-keep:]
    data["queries"] = (data["queries"] + queries)[-60:]
    try:
        atomic_write_json(USED_FILE, data)
    except OSError as exc:
        logger.debug(f"could not save used footage: {exc}")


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
                        vault_dir: Path | None, theme_key: str, session=None) -> list[dict]:
    """Combine local vault + Pexels + Pixabay candidates for *query*, sorted by score."""
    cands: list[dict] = []
    if vault_dir:
        cands.extend(search_vault(vault_dir, theme_key, query))
    if pexels_key:
        cands.extend(search(query, width, height, pexels_key, session))
    if pb_key:
        cands.extend(search_pixabay(query, width, height, pb_key, session))
    cands.sort(key=lambda c: -float(c.get("_score", 0)))
    return cands


def collect_footage(plan: dict, theme: dict, work: Path, s, check_stop=None, seed: str = "",
                    theme_key: str = "") -> FootageResult:
    """Download + loop one verified real clip per scene of *plan*. Raises FootageUnavailable when none fit."""
    import requests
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
    session = requests.Session()
    rng = random.Random(seed or str(work))
    history = load_used()
    earlier = set(history["ids"])
    used: set = {c.get("id") for c in cache.values()}
    grade = (theme or {}).get("color_grade") if getattr(s, "color_grade", True) else None
    res = FootageResult(clips=[])
    scenes = plan.get("scenes") or []
    for i, sc in enumerate(scenes):
        if check_stop:
            check_stop("while collecting footage")
        loop = fdir / f"{i:02d}_loop_{s.width}x{s.height}.mp4"
        choice = cache.get(str(i))
        if not choice:
            fallback = None
            qs = scene_queries(sc, theme or {}, rng)
            done_q = {c.get("query", "").lower() for c in cache.values()}
            qs = [q for q in qs if q.lower() not in done_q] + [q for q in qs if q.lower() in done_q]
            for q in qs[:8]:
                try:
                    cands = _search_all_sources(q, s.width, s.height, key, pb_key, vault_dir, theme_key, session)
                except FootageUnavailable:
                    raise
                except Exception as exc:
                    logger.warning(f"Footage search '{q}' failed: {type(exc).__name__}")
                    continue
                fresh = [c for c in cands if c["id"] not in used and c["id"] not in earlier]
                verified: list[tuple[float, dict]] = []
                for c in fresh[:6]:
                    ok, vscore, reason = evaluate_candidate(c, q, theme or {}, s=s, session=session)
                    if ok:
                        verified.append((vscore, dict(c, query=q, vision_score=vscore, vision_reason=reason)))
                    else:
                        logger.info(f"Footage skipped ({c.get('id')} for '{q}'): {reason}")
                    if len(verified) >= 3:
                        break
                if verified:
                    verified.sort(key=lambda item: -item[0])
                    best_score = verified[0][0]
                    top_tier = [c for sc_, c in verified if sc_ >= best_score - 1.0]
                    choice = rng.choice(top_tier)
                if fallback is None:
                    fb = next((c for c in cands if c["id"] not in used), None)
                    if fb:
                        fallback = dict(fb, query=q, vision_score=5.0, vision_reason="fallback")
                if choice:
                    break
            choice = choice or fallback
            if choice:
                choice = {k: v for k, v in choice.items() if not k.startswith("_")}
            if not choice:
                logger.warning(f"No real footage found for scene {i} ({sc.get('scene')})")
                continue
            cache[str(i)] = choice
            cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")
        used.add(choice["id"])
        raw = Path(choice["local_path"]) if choice.get("local_path") else (fdir / f"{i:02d}_raw_{choice['id']}.mp4")
        try:
            logger.info(
                f"Footage {i + 1}: '{choice['query']}' -> {choice.get('width')}x{choice.get('height')}, "
                f"{choice.get('duration', 0):.0f}s (score={choice.get('vision_score', '?')})"
            )
            if not choice.get("local_path"):
                download(choice["link"], raw, session)
            if getattr(s, "vision_verify", True) and not choice.get("local_path") and raw.exists() and raw.stat().st_size > 0:
                if not clip_is_calm(raw):
                    logger.info(f"Footage {i + 1}: rejected shaky/fast-cut clip {choice['id']}")
                    cache.pop(str(i), None)
                    continue
            try:
                length = prepare_loop(raw, loop, s, grade=grade) if grade else prepare_loop(raw, loop, s)
            except TypeError:
                length = prepare_loop(raw, loop, s)
        except FootageUnavailable as exc:
            logger.warning(str(exc))
            cache.pop(str(i), None)
            continue
        except Exception as exc:
            logger.warning(f"Footage {i + 1} failed ({type(exc).__name__}: {exc}) — skipping this scene")
            cache.pop(str(i), None)
            continue
        seconds = float(sc.get("seconds") or 180)
        res.clips.append((loop, seconds))
        prev = still(loop, loop.with_suffix(".jpg"), at=min(4.0, length / 3))
        res.previews.append(prev)
        res.scores[prev.name] = float(choice.get("vision_score") or 6.0)
        res.credits.append(choice["credit"])
        res.queries.append(choice["query"])
        src = choice.get("source") or "pexels_video"
        if src not in res.sources:
            res.sources.append(src)
    cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    if res.clips:
        remember_used([c.get("id") for c in cache.values()], res.queries)
    if len(res.clips) < 1:
        raise FootageUnavailable("no usable real footage was found for this video's scenes")
    if len(res.clips) == 1 and len(scenes) > 1:
        res.clips.append(res.clips[0])
    return res
