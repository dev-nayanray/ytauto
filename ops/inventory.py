"""
One inventory of every video the system has made, across all pipelines.

Each pipeline keeps a folder per video (main: OUTPUT_DIR/<slug>, meditation:
<out_root>/med_*, tutorial: <out_root>/<slug>) with the same marker files:
video.mp4, seo.json, thumbnail.jpg, uploaded.txt (YouTube video id),
publish_at.txt, held_for_review.json, rejected.json. This module reads those
markers (plus the main pipeline's DB row when there is one) into one shape,
so the manager, the auditor and the reports never need pipeline-specific code.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

PIPELINES = ("main", "meditation", "tutorial")


def pipeline_roots() -> dict[str, Optional[Path]]:
    roots: dict[str, Optional[Path]] = {"main": None, "meditation": None, "tutorial": None}
    try:
        from config import OUTPUT_DIR
        roots["main"] = Path(OUTPUT_DIR)
    except Exception as exc:
        logger.debug(f"main root: {exc}")
    try:
        from meditation import settings as ms
        roots["meditation"] = Path(ms.load().out_root)
    except Exception as exc:
        logger.debug(f"meditation root: {exc}")
    try:
        from tutorial import settings as ts
        roots["tutorial"] = Path(ts.load().out_root)
    except Exception as exc:
        logger.debug(f"tutorial root: {exc}")
    return roots


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _status(d: Path, publish_at: str) -> str:
    if (d / "rejected.json").exists():
        return "rejected"
    if (d / "uploaded.txt").exists():
        if publish_at:
            try:
                if datetime.fromisoformat(publish_at.replace("Z", "+00:00")) > datetime.now(timezone.utc):
                    return "scheduled"
            except ValueError:
                pass
        return "published"
    if (d / "held_for_review.json").exists():
        return "held"
    if (d / "video.mp4").exists():
        return "ready" if (d / "seo.json").exists() else "assembled"
    return "in_progress"


def describe(d: Path, pipeline: str) -> dict:
    seo = _read_json(d / "seo.json")
    publish_at = _read_text(d / "publish_at.txt")
    thumb = next((d / n for n in ("thumbnail.jpg", "thumbnail.png") if (d / n).exists()), None)
    video = d / "video.mp4"
    try:
        created = datetime.fromtimestamp(d.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
    except OSError:
        created = ""
    item = {
        "slug": d.name,
        "pipeline": pipeline,
        "dir": str(d),
        "status": _status(d, publish_at),
        "title": seo.get("title") or d.name.replace("_", " "),
        "description_len": len(seo.get("description") or ""),
        "tags": list(seo.get("tags") or [])[:40],
        "hashtags": list(seo.get("hashtags") or [])[:10],
        "has_seo": bool(seo),
        "has_thumbnail": thumb is not None,
        "thumbnail_path": str(thumb) if thumb else "",
        "has_video": video.exists(),
        "video_mb": round(video.stat().st_size / 1_048_576, 1) if video.exists() else 0,
        "video_id": _read_text(d / "uploaded.txt"),
        "publish_at": publish_at,
        "created_at": created,
    }
    if pipeline == "meditation":
        item["theme"] = seo.get("theme")
        item["minutes"] = seo.get("minutes")
    held = _read_json(d / "held_for_review.json")
    if held:
        item["held_reason"] = held.get("reasons") or held.get("reason")
        if held.get("quality_score") is not None:
            item["held_quality_score"] = held.get("quality_score")
    return item


def _dirs(root: Optional[Path], pipeline: str) -> list[Path]:
    if not root or not root.exists():
        return []
    out = []
    for d in root.iterdir():
        if not d.is_dir() or d.name.startswith(("_", ".")):
            continue
        if pipeline == "meditation" and not d.name.startswith("med_"):
            continue
        if not any((d / n).exists() for n in ("video.mp4", "seo.json", "script.txt", "plan.json", "lesson.json")):
            continue
        out.append(d)
    return out


def list_videos(pipeline: str = "all", status: str = "all", limit: int = 200) -> list[dict]:
    roots = pipeline_roots()
    items: list[dict] = []
    for name in PIPELINES:
        if pipeline not in ("all", name):
            continue
        for d in _dirs(roots.get(name), name):
            try:
                items.append(describe(d, name))
            except Exception as exc:
                logger.debug(f"inventory skip {d}: {exc}")
    if status != "all":
        items = [i for i in items if i["status"] == status]
    _merge_db(items)
    items.sort(key=lambda i: i.get("created_at") or "", reverse=True)
    return items[:limit]


def _merge_db(items: list[dict]) -> None:
    """Add performance numbers from the DB (filled by the analytics sync) where they exist."""
    try:
        import db
        rows = {r["slug"]: r for r in db.get_all_videos()}
    except Exception:
        return
    keep = ("views", "likes", "comments", "avg_percentage_viewed", "watch_time_minutes",
            "subscribers_gained", "quality_score", "gate_passed", "state", "last_error", "keyword")
    for it in items:
        row = rows.get(it["slug"])
        if row:
            for k in keep:
                if row.get(k) is not None:
                    it[k] = row.get(k)


def find(slug: str) -> Optional[dict]:
    slug = (slug or "").strip()
    if not slug or "/" in slug or "\\" in slug or ".." in slug:
        return None
    roots = pipeline_roots()
    for name in PIPELINES:
        root = roots.get(name)
        if root and (root / slug).is_dir():
            item = describe(root / slug, name)
            _merge_db([item])
            return item
    return None


def counts() -> dict:
    out: dict[str, dict[str, int]] = {}
    for v in list_videos(limit=100000):
        p = out.setdefault(v["pipeline"], {})
        p[v["status"]] = p.get(v["status"], 0) + 1
        p["total"] = p.get("total", 0) + 1
    return out
