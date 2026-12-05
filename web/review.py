"""Human review queue (Quality Gate holds): list, detail, approve, reject.

Split out of dashboard.py. Names that live in another web module are
referenced as ``_<module>.name`` (looked up at call time), so shared state
such as ``_core._running`` stays a single value across modules.
"""
import asyncio
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from config import OUTPUT_DIR, YOUTUBE_CLIENT_SECRETS, YOUTUBE_TOKEN_FILE
from jsonio import atomic_write_text as _atomic_write_text

from web import core as _core
from web import videos as _videos
from web.core import logger, BASE

router = APIRouter()


def _review_queue_slugs() -> list[str]:
    """
    Slugs needing a human decision: either the Quality Gate explicitly held
    them, OR they have real production progress (a fully assembled video)
    but never reached a final disposition (uploaded / held / rejected /
    approved). That second category exists because a mid-pipeline failure
    — a network blip, an exhausted API credit balance, anything — used to
    leave the video completely invisible: not in this queue, not retried,
    just a wasted render sitting on disk with no trace anywhere except a
    log line. Dry-run videos land here too, by the same logic — a fully
    produced video that was never given an upload/discard decision is
    exactly what this queue is for, dry run or not.
    """
    if not OUTPUT_DIR.exists():
        return []
    slugs: list[str] = []
    for d in OUTPUT_DIR.iterdir():
        if not d.is_dir():
            continue
        if (d / "held_for_review.json").exists():
            slugs.append(d.name)
            continue
        if (d / "uploaded.txt").exists() or (d / "rejected.json").exists():
            continue   # already has a final disposition — nothing to review
        # approved_for_review.json without uploaded.txt = approved but the
        # upload never completed (older versions renamed before uploading):
        # keep it visible so it can be retried.
        if (d / "video.mp4").exists():
            slugs.append(d.name)   # stuck: real progress, no final disposition
    return slugs


def _build_review_detail(slug: str) -> dict | None:
    video_dir = _core._safe_video_dir(slug) or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.is_dir():
        return None
    if (video_dir / "uploaded.txt").exists() or (video_dir / "rejected.json").exists():
        return None   # already resolved — not part of the queue

    import db as _db
    import quality_gate as _qg

    held_path = video_dir / "held_for_review.json"
    # The real keyword (punctuation intact) is stored by the gate/pipeline;
    # rebuilding it from the slug lost characters and broke the idea lookup.
    keyword = ((_db.get_video(slug) or {}).get("keyword") or slug.replace("_", " "))
    seo = {}
    seo_path = video_dir / "seo.json"
    if seo_path.exists():
        try:
            seo = json.loads(seo_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    approved_path = video_dir / "approved_for_review.json"
    if held_path.exists():
        held = json.loads(held_path.read_text(encoding="utf-8"))
    elif approved_path.exists():
        held = json.loads(approved_path.read_text(encoding="utf-8"))
        held["reasons"] = [*held.get("reasons", []),
                           "Approved earlier, but the upload never completed — approve again to retry."]
    elif (video_dir / "video.mp4").exists():
        # Stuck, not gate-held: never reached a final disposition. Could be
        # a dry run (gate is intentionally skipped for those) or a real run
        # that crashed after assembling the video but before finishing SEO/
        # thumbnail/upload. Distinguish by what's actually missing rather
        # than guessing.
        missing = [name for name, path in (
            ("SEO metadata", seo_path), ("thumbnail", video_dir / "thumbnail.jpg"),
        ) if not path.exists()]
        if missing:
            reasons = [f"Pipeline was interrupted before completing — missing: {', '.join(missing)}. "
                       f"Re-run the pipeline for this keyword to resume, or reject to discard."]
        else:
            reasons = ["Video was fully produced but never uploaded, held, or rejected — "
                       "most likely a dry run. Approve to publish it for real, or reject to discard."]
        held = {"quality_score": None, "scores": {}, "reasons": reasons}
    else:
        return None

    idea = next((i for i in _db.get_ideas(limit=1000)
                 if i.keyword.strip().lower() == keyword.strip().lower()), None)
    title_variants = _db.get_variants(slug, "title")
    thumb_variants = _db.get_variants(slug, "thumbnail")
    hook_variants = _db.get_variants(slug, "hook")
    chosen_title = next((v for v in title_variants if v.get("chosen")), None)
    chosen_thumb = next((v for v in thumb_variants if v.get("chosen")), None)
    chosen_hook = next((v for v in hook_variants if v.get("chosen")), None)

    last_err = video_dir / "last_upload_error.txt"
    if last_err.exists():
        held = {**held, "reasons": [*held.get("reasons", []),
                f"Last upload attempt failed: {last_err.read_text(encoding='utf-8')[:300]}"]}

    quality_score = held.get("quality_score")
    topic_score = idea.viral_score if idea else None
    estimate = _qg.estimate_views_and_subscribers(quality_score or 0, topic_score)

    if quality_score is None:
        recommendation = "Never gated — this video didn't fail a check, it just never finished the pipeline (see reasons). Verify it manually before publishing."
    elif quality_score >= _qg.MIN_QUALITY_SCORE:
        recommendation = "Borderline — gate passed on aggregate but flagged sub-checks. Review before publishing."
    elif quality_score >= _qg.MIN_QUALITY_SCORE - 15:
        recommendation = "Weak — several signals below floor. Publish only if you've reviewed the specific issues."
    else:
        recommendation = "Do not publish as-is — quality score is well below the floor across multiple checks."

    try:
        import channels as _ch
        main_cid = _ch.resolve("main")
        main_title = _ch.channel_title("main") or "Main channel"
    except Exception:
        main_cid, main_title = None, "Main channel"

    return {
        "slug": slug, "keyword": keyword,
        "source": "main",
        "channel_id": main_cid,
        "channel_title": main_title,
        "title": seo.get("title") or (chosen_title or {}).get("content") or keyword,
        "title_alternatives": seo.get("title_alternatives", []),
        "hook": (chosen_hook or {}).get("content"),
        "thumbnail_url": f"/output/{slug}/thumbnail.jpg",
        "video_url": f"/output/{slug}/video.mp4" if (video_dir / "video.mp4").exists() else None,
        "topic_score": topic_score,
        "competition_score": (idea.sub_scores.get("competition") if idea else None),
        "trend_score": (idea.sub_scores.get("trend_momentum") if idea else None),
        "title_score": (chosen_title or {}).get("score"),
        "thumbnail_score": (chosen_thumb or {}).get("score"),
        "hook_score": (chosen_hook or {}).get("score"),
        "predicted_ctr": held.get("scores", {}).get("predicted_ctr"),
        "predicted_retention": held.get("scores", {}).get("predicted_retention"),
        "predicted_views": estimate["predicted_views"],
        "predicted_subscribers": estimate["predicted_subscribers"],
        "quality_score": quality_score,
        "reasons": held.get("reasons", []),
        "publish_recommendation": recommendation,
    }


def _meditation_queue_slugs() -> list[str]:
    """Held or un-uploaded completed videos in Meditation Studio's output folder."""
    try:
        from meditation import settings as _ms
        root = _ms.load().out_root
        if not root.exists():
            return []
        slugs: list[str] = []
        for d in root.iterdir():
            if not d.is_dir() or not d.name.startswith("med_"):
                continue
            if (d / "uploaded.txt").exists() or (d / "rejected.json").exists():
                continue
            if (d / "held_for_review.json").exists() or (d / "video.mp4").exists():
                slugs.append(d.name)
        return slugs
    except Exception:
        return []


def _build_meditation_review_detail(slug: str) -> dict | None:
    try:
        from web import meditation as _wm
        d = _wm._safe_dir(slug)
    except Exception:
        d = None
    if d is None or not d.is_dir():
        return None
    if (d / "uploaded.txt").exists() or (d / "rejected.json").exists():
        return None

    seo = {}
    if (d / "seo.json").exists():
        try:
            seo = json.loads((d / "seo.json").read_text(encoding="utf-8"))
        except Exception:
            pass
    man = {}
    if (d / "manifest.json").exists():
        try:
            man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        except Exception:
            pass

    held_path = d / "held_for_review.json"
    if held_path.exists():
        try:
            held = json.loads(held_path.read_text(encoding="utf-8"))
        except Exception:
            held = {"quality_score": None, "reasons": ["Held for review"]}
    elif (d / "video.mp4").exists():
        missing = [nm for nm, p in (("SEO metadata", d / "seo.json"), ("thumbnail", d / "thumbnail.jpg")) if not p.exists()]
        reasons = ([f"Meditation render interrupted — missing: {', '.join(missing)}."] if missing else
                   ["Meditation video is ready and awaiting upload approval (dry run or unuploaded)."])
        held = {"quality_score": None, "reasons": reasons}
    else:
        return None

    last_err = d / "last_upload_error.txt"
    if last_err.exists():
        held = {**held, "reasons": [*held.get("reasons", []),
                f"Last upload failed: {last_err.read_text(encoding='utf-8', errors='replace')[:300]}"]}

    try:
        import channels as _ch
        med_cid = _ch.resolve("meditation")
        med_title = _ch.channel_title("meditation") or "Meditation Studio"
    except Exception:
        med_cid, med_title = None, "Meditation Studio"

    theme_label = man.get("theme") or seo.get("theme") or "Meditation"
    mins = man.get("minutes") or seo.get("minutes")
    fmt = man.get("format_style") or seo.get("format_style") or ""
    rec = (
        "Held by Meditation Studio checks — inspect reasons and preview before uploading."
        if held_path.exists()
        else "Ready in Meditation Studio — preview video & thumbnail, then approve to upload or upload manually."
    )
    return {
        "slug": slug,
        "keyword": f"{theme_label}" + (f" ({int(round(mins))} min)" if mins else ""),
        "source": "meditation",
        "channel_id": med_cid,
        "channel_title": med_title,
        "title": seo.get("title") or man.get("angle") or slug,
        "title_alternatives": [],
        "hook": man.get("angle"),
        "thumbnail_url": f"/output_meditation/{slug}/thumbnail.jpg" if (d / "thumbnail.jpg").exists() else None,
        "video_url": f"/output_meditation/{slug}/video.mp4" if (d / "video.mp4").exists() else None,
        "minutes": mins,
        "format_style": fmt,
        "playlist": man.get("playlist") or seo.get("playlist"),
        "quality_score": held.get("quality_score"),
        "predicted_ctr": None,
        "predicted_retention": None,
        "reasons": held.get("reasons", []),
        "publish_recommendation": rec,
    }


def _matches_review_channel(item: dict, channel: str) -> bool:
    if not channel or channel == "all":
        return True
    ch = channel.strip()
    if ch == "main":
        return item.get("source") == "main"
    if ch == "meditation":
        return item.get("source") == "meditation"
    try:
        import channels as _ch
        if _ch.resolve("main") == ch and item.get("source") == "main":
            return True
        if _ch.resolve("meditation") == ch and item.get("source") == "meditation":
            return True
    except Exception:
        pass
    return item.get("channel_id") == ch


@router.get("/api/review/queue")
async def review_queue(channel: str = "all") -> JSONResponse:
    details = [d for d in (_build_review_detail(s) for s in _review_queue_slugs()) if d]
    details += [d for d in (_build_meditation_review_detail(s) for s in _meditation_queue_slugs()) if d]
    if channel and channel != "all":
        details = [d for d in details if _matches_review_channel(d, channel)]
    details.sort(key=lambda d: (d.get("quality_score") is not None, d.get("quality_score") or 0))
    return JSONResponse({"queue": details, "channel": channel or "all"})


@router.get("/api/review/{slug}")
async def review_detail(slug: str) -> JSONResponse:
    detail = _build_review_detail(slug) or (_build_meditation_review_detail(slug) if slug.startswith("med_") else None)
    if not detail:
        return JSONResponse({"error": "not found or not held for review"}, status_code=404)
    return JSONResponse(detail)


@router.post("/api/review/{slug}/approve")
async def review_approve(slug: str) -> JSONResponse:
    """
    Human override: upload anyway. Works for BOTH main pipeline and Meditation Studio videos.
    """
    video_dir = _core._safe_video_dir(slug)
    if (video_dir is None or not video_dir.is_dir()) and slug.startswith("med_"):
        from web import meditation as _wm
        return await _wm.meditation_approve(slug)
    if video_dir is None or not video_dir.is_dir():
        return JSONResponse({"error": "not found"}, status_code=404)
    if not (video_dir / "video.mp4").exists():
        return JSONResponse({"error": "no assembled video for this keyword yet"}, status_code=400)
    if not (video_dir / "seo.json").exists():
        return JSONResponse({
            "error": "SEO metadata was never generated for this video — "
                     "re-run the pipeline for this keyword to resume it before it can be uploaded",
        }, status_code=400)

    resp = await _videos.manual_upload(slug, approved=True)
    try:
        import telegram_bot as _tg
        await asyncio.to_thread(
            _tg.send, f"✅ <b>Approved from review queue</b>\n🔑 {_tg.esc(slug.replace('_',' ')[:60])}")
    except Exception:
        pass
    return resp


@router.post("/api/review/{slug}/reject")
async def review_reject(slug: str) -> JSONResponse:
    """
    Leave unpublished. Works for BOTH main pipeline and Meditation Studio videos.
    """
    video_dir = _core._safe_video_dir(slug)
    if (video_dir is None or not video_dir.is_dir()) and slug.startswith("med_"):
        from web import meditation as _wm
        return await _wm.meditation_reject(slug)
    video_dir = video_dir or (OUTPUT_DIR / "__invalid_slug__")
    if not video_dir.is_dir():
        return JSONResponse({"error": "not found"}, status_code=404)

    held_path = video_dir / "held_for_review.json"
    data: dict = {}
    if held_path.exists():
        data = json.loads(held_path.read_text(encoding="utf-8"))
        held_path.unlink()
    data["rejected"] = True
    _atomic_write_text((video_dir / "rejected.json"), json.dumps(data, indent=2, ensure_ascii=False))
    try:
        import db as _db
        _db.set_video_state(slug, "rejected")
    except Exception:
        pass
    try:
        import telegram_bot as _tg
        await asyncio.to_thread(
            _tg.send, f"🚫 <b>Rejected from review queue</b>\n🔑 {_tg.esc(slug.replace('_',' ')[:60])}")
    except Exception:
        pass
    return JSONResponse({"status": "rejected", "slug": slug})
