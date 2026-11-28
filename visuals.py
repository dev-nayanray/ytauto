"""
Downloads landscape video clips from the Pexels Videos API.

Uses a two-pass search:
  1. Exact keyword query.
  2. If < CLIPS_PER_KEYWORD results, retry with the first two words as a
     broader fallback query.
"""
import logging
import time
from pathlib import Path
from typing import Optional

import requests

from config import CLIPS_PER_KEYWORD, PEXELS_API_KEY

logger = logging.getLogger(__name__)

_SEARCH_URL = "https://api.pexels.com/videos/search"
_TIMEOUT = 120  # seconds per clip download


def download_clips(keyword: str, clips_dir: Path) -> list[Path]:
    """
    Download up to CLIPS_PER_KEYWORD MP4 clips for *keyword* into *clips_dir*.
    Already-downloaded clips are skipped (idempotent).
    Returns list of available clip paths.
    """
    clips_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(clips_dir.glob("clip_*.mp4"))

    if len(existing) >= CLIPS_PER_KEYWORD:
        logger.info(f"All {CLIPS_PER_KEYWORD} clips already present, skipping download.")
        return existing[:CLIPS_PER_KEYWORD]

    already = {p.name for p in existing}
    downloaded: list[Path] = list(existing)

    # Build query list: exact → broad fallback
    words = keyword.split()
    queries = [keyword]
    if len(words) > 2:
        queries.append(" ".join(words[:2]))

    raw_videos: list[dict] = []
    for q in queries:
        raw_videos = _search_pexels(q, per_page=CLIPS_PER_KEYWORD * 2)
        if raw_videos:
            break

    if not raw_videos:
        logger.warning(f"Pexels returned no videos for '{keyword}'")
        return downloaded

    clip_idx = len(downloaded)
    for video in raw_videos:
        if len(downloaded) >= CLIPS_PER_KEYWORD:
            break
        dest_name = f"clip_{clip_idx:02d}.mp4"
        if dest_name in already:
            clip_idx += 1
            continue

        url = _best_url(video)
        if not url:
            continue

        dest = clips_dir / dest_name
        try:
            _stream_download(url, dest)
            downloaded.append(dest)
            logger.info(f"  ↓ {dest_name}  (id={video['id']})")
        except Exception as exc:
            logger.warning(f"  Clip {clip_idx} download failed: {exc}")
        clip_idx += 1
        time.sleep(0.25)

    logger.info(f"{len(downloaded)} clips ready in {clips_dir}")
    return downloaded[:CLIPS_PER_KEYWORD]


def _search_pexels(query: str, per_page: int, _retries: int = 3) -> list[dict]:
    """Search Pexels; waits and retries on HTTP 429 (200 requests/hour free tier).

    A scene-synced video makes one or two searches per segment (up to ~80),
    so hitting the rate limit mid-video used to leave whole stretches of the
    plan without footage.
    """
    for attempt in range(_retries + 1):
        try:
            resp = requests.get(
                _SEARCH_URL,
                headers={"Authorization": PEXELS_API_KEY},
                params={
                    "query": query,
                    "per_page": per_page,
                    "orientation": "landscape",
                    "size": "medium",
                },
                timeout=30,
            )
            if resp.status_code == 429 and attempt < _retries:
                wait = min(60, int(resp.headers.get("Retry-After", 0) or 0) or 10 * (attempt + 1))
                logger.warning(f"Pexels rate limit hit — waiting {wait}s before retrying '{query}'")
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.json().get("videos", [])
        except requests.RequestException as exc:
            logger.error(f"Pexels search failed for '{query}': {exc}")
            return []
    return []


def _best_url(video: dict) -> Optional[str]:
    """
    Select the best MP4 URL from a Pexels video object.
    Prefers ≤ 1 080 p to save bandwidth; returns the highest resolution within that.
    """
    files = video.get("video_files", [])
    best_url = None
    best_width = 0
    for f in files:
        link = f.get("link", "")
        width = f.get("width", 0)
        if ".mp4" not in link.lower():
            continue
        if 0 < width <= 1920 and width > best_width:
            best_url = link
            best_width = width
    return best_url


def _stream_download(url: str, dest: Path) -> None:
    """Download to <dest>.part and rename on success, so an interrupted
    download is never mistaken for a finished clip on the next run."""
    part = dest.with_name(dest.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=_TIMEOUT) as r:
            r.raise_for_status()
            with open(part, "wb") as f:
                for chunk in r.iter_content(chunk_size=65_536):
                    f.write(chunk)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


# ═════════════════════════════════════════════════════════════════════════════
# Dynamic Visual Engine — one distinct clip per script segment, never a
# looped flat pool. Consumes the per-segment plan from visual_planner.py.
# See visual_planner.py's module docstring for why this exists (root cause
# #2 in the v2 audit).
# ═════════════════════════════════════════════════════════════════════════════

def download_clips_for_plan(plan: list[dict], clips_dir: Path) -> list[dict]:
    """
    Download one distinct clip per segment in *plan*, using each segment's
    stock_footage_query. No Pexels video ID is reused across segments within
    the same video (the "no repeated clips" requirement) — if a query only
    turns up already-used clips, retries with a broader 2-keyword query
    before giving up on that specific segment.

    Returns *plan* with a "clip_path" key added to every segment (None if no
    unique clip could be found — assemble_video_from_plan() handles that
    gracefully by holding a neighboring frame rather than failing).
    """
    clips_dir.mkdir(parents=True, exist_ok=True)
    used_video_ids: set[int] = set()
    result: list[dict] = []

    for i, seg in enumerate(plan):
        dest = clips_dir / f"seg_{i:03d}.mp4"
        if dest.exists():
            result.append({**seg, "clip_path": dest})
            continue

        clip_path = _download_one_unique(seg["stock_footage_query"], dest, used_video_ids)
        if clip_path is None and seg.get("visual_keywords"):
            broad_query = " ".join(seg["visual_keywords"][:2])
            clip_path = _download_one_unique(broad_query, dest, used_video_ids)
        result.append({**seg, "clip_path": clip_path})
        time.sleep(0.2)

    covered = sum(1 for r in result if r["clip_path"])
    logger.info(f"Visual Engine: {covered}/{len(plan)} segments matched to a distinct clip")
    return result


def _download_one_unique(query: str, dest: Path, used_video_ids: set[int]) -> Optional[Path]:
    """Download the first Pexels result for *query* whose video ID isn't already in use."""
    videos = _search_pexels(query, per_page=10)
    for video in videos:
        if video.get("id") in used_video_ids:
            continue
        url = _best_url(video)
        if not url:
            continue
        try:
            _stream_download(url, dest)
            used_video_ids.add(video["id"])
            return dest
        except Exception as exc:
            logger.debug(f"Segment clip download failed for '{query}' (id={video.get('id')}): {exc}")
            continue
    return None
