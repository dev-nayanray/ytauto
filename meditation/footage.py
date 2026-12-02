"""
Real filmed footage for meditation videos (visual_mode = "footage").

For every scene of the script, a search term (Claude's `footage_query`, then
the theme's queries, then a per-scene default) is looked up in the Pexels
video library. The best landscape clip that reaches the target resolution is
downloaded, scaled/cropped to the exact frame size and turned into a
*seamless loop*: its last seconds cross-fade into its first seconds, so it can
repeat for hours without a visible jump. render.build_scene_loop() then
cross-fades the scene loops into one cycle, exactly like the animated scenes.

Pexels videos are free to use (credit is appreciated and added to the
description). Downloads and prepared loops are cached in the work folder, so
a stopped run resumes without downloading again.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.pexels.com/videos/search"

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
_BAD_WORDS = ("woman", "man ", "people", "person", "girl", "boy", "couple", "selfie", "dance",
              "party", "traffic", "city street", "car ", "text", "logo")


class FootageUnavailable(RuntimeError):
    """No suitable footage could be found / downloaded (caller falls back to animated scenes)."""


@dataclass
class FootageResult:
    clips: list[tuple[Path, float]]             # (seamless loop, seconds on screen)
    previews: list[Path] = field(default_factory=list)
    credits: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)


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
    slug = (video.get("url") or "").lower().replace("-", " ")
    return any(w in slug + " " for w in _BAD_WORDS)


def _match(query: str, page_url: str) -> float:
    """Share of the query's words found in the clip's Pexels description (its URL slug)."""
    words = [w for w in query.lower().split() if len(w) > 2]
    slug = page_url.lower().replace("-", " ")
    return sum(w.rstrip("s") in slug for w in words) / max(1, len(words))


def search(query: str, width: int, height: int, key: str, session=None, per_page: int = 20) -> list[dict]:
    """Candidate clips for *query*, best first: [{id, link, width, height, duration, credit, page}]."""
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
        out.append({"id": v.get("id"), "link": f["link"], "width": f["width"], "height": f["height"],
                    "duration": dur, "page": v.get("url"), "image": v.get("image"),
                    "credit": f"Video by {user} on Pexels: {v.get('url')}",
                    # native resolution first, then clips whose description matches the search words,
                    # then 15-60 s clips (long enough to loop calmly)
                    "_score": (f["height"] >= height) * 100 + _match(query, v.get("url") or "") * 25
                              + min(dur, 60) - max(0.0, dur - 90) * 0.2})
    out.sort(key=lambda c: -c["_score"])
    return out


def too_dark(image_url: str | None, session=None, min_mean: float = 14.0) -> bool:
    """True when the clip's preview picture is nearly black (e.g. specks of snow on black)."""
    if not image_url:
        return False
    import io
    import requests
    from PIL import Image, ImageStat
    try:
        r = (session or requests).get(image_url, timeout=15)
        if not r.ok:
            return False
        img = Image.open(io.BytesIO(r.content)).convert("L").resize((160, 90))
        return ImageStat.Stat(img).mean[0] < min_mean
    except Exception:
        return False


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


def loop_filter(length: float, width: int, height: int, fps: int, xfade: float) -> str:
    """
    Scale/crop to the frame, then make the clip loop seamlessly: play [xfade, L]
    and cross-fade its last *xfade* seconds into [0, xfade] — the output ends
    exactly where it starts. Output length = L - xfade.
    """
    return (f"[0:v]trim=0:{length:.3f},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},fps={fps},format=yuv420p,split[a][b];"
            f"[a]trim=start={xfade:.3f},setpts=PTS-STARTPTS[A];"
            f"[b]trim=0:{xfade:.3f},setpts=PTS-STARTPTS[B];"
            f"[A][B]xfade=transition=fade:duration={xfade:.3f}:offset={length - 2 * xfade:.3f},format=yuv420p[v]")


def prepare_loop(raw: Path, dest: Path, s, max_len: float = 60.0, xfade: float = 2.5) -> float:
    """Turn a downloaded clip into a seamless loop at the video's size. Returns the loop length (s)."""
    from assemble import _ffmpeg
    length = min(probe_duration(raw), max_len)
    if length < 8:
        raise FootageUnavailable(f"{raw.name} is too short ({length:.1f}s)")
    xfade = min(xfade, length / 4)
    if not (dest.exists() and dest.stat().st_size > 0):
        _ffmpeg("-i", str(raw), "-filter_complex", loop_filter(length, s.width, s.height, s.fps, xfade),
                "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "15",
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
    """{"ids": [pexels video ids used by earlier videos], "queries": [...]} — newest last."""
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
    import random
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


def collect_footage(plan: dict, theme: dict, work: Path, s, check_stop=None, seed: str = "") -> FootageResult:
    """Download + loop one real clip per scene of *plan*. Raises FootageUnavailable when none fit."""
    import requests
    key = api_key()
    if not key:
        raise FootageUnavailable("PEXELS_API_KEY is not set — add it in Settings")
    fdir = work / "footage"
    fdir.mkdir(parents=True, exist_ok=True)
    cache_file = fdir / "choices.json"
    try:
        cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    except ValueError:
        cache = {}
    import random
    session = requests.Session()
    rng = random.Random(seed or str(work))
    history = load_used()
    earlier = set(history["ids"])               # clips used by EARLIER videos: avoided while others exist
    used: set = {c.get("id") for c in cache.values()}
    res = FootageResult(clips=[])
    for i, sc in enumerate(plan.get("scenes") or []):
        if check_stop:
            check_stop("while collecting footage")
        loop = fdir / f"{i:02d}_loop_{s.width}x{s.height}.mp4"
        choice = cache.get(str(i))
        if not choice:
            fallback = None                       # a clip an earlier video used — only if nothing fresh exists
            qs = scene_queries(sc, theme, rng)
            done_q = {c.get("query", "").lower() for c in cache.values()}
            qs = [q for q in qs if q.lower() not in done_q] + [q for q in qs if q.lower() in done_q]
            for q in qs[:8]:
                try:
                    cands = search(q, s.width, s.height, key, session)
                except FootageUnavailable:
                    raise
                except Exception as exc:
                    logger.warning(f"Pexels search '{q}' failed: {type(exc).__name__}")
                    continue
                fresh = [c for c in cands if c["id"] not in used and c["id"] not in earlier]
                # a little randomness among the best matches, so the same query looks different next time;
                # nearly-black clips (night shots with nothing visible) are skipped before downloading
                top = [c for c in fresh[:5] if not too_dark(c.get("image"), session)][:3]
                choice = rng.choice(top) if top else None
                if fallback is None:
                    fallback = next((c for c in cands if c["id"] not in used), None)
                    if fallback:
                        fallback = dict(fallback, query=q)
                if choice:
                    choice = dict(choice, query=q)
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
        raw = fdir / f"{i:02d}_raw_{choice['id']}.mp4"
        try:
            logger.info(f"Footage {i + 1}: '{choice['query']}' -> {choice['width']}x{choice['height']}, "
                        f"{choice['duration']:.0f}s")
            download(choice["link"], raw, session)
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
        res.previews.append(still(loop, loop.with_suffix(".jpg"), at=min(4.0, length / 3)))
        res.credits.append(choice["credit"])
        res.queries.append(choice["query"])
    cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    if res.clips:
        remember_used([c.get("id") for c in cache.values()], res.queries)
    if len(res.clips) < 1:
        raise FootageUnavailable("no usable real footage was found for this video's scenes")
    if len(res.clips) == 1:                      # one clip: still cross-fade it back into itself
        res.clips.append(res.clips[0])
    return res
