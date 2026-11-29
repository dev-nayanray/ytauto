"""
Meditation pipeline: one call produces (and optionally uploads) one video.

  theme → images → soundtrack → render (30–60+ min) → checks → SEO →
  thumbnail → scheduled upload to the meditation channel

Every stage is resumable: re-running the same video reuses finished images,
the soundtrack, rendered segments and the final video. Per-video state is
recorded in the same database as the main channel (slugs start with "med_").
"""
from __future__ import annotations

import json
import logging
import math
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from meditation import images as med_images
from meditation import music as med_music
from meditation import render as med_render
from meditation import seo as med_seo
from meditation import settings as med_settings
from meditation import thumbnail as med_thumb
from meditation.themes import pick_theme

logger = logging.getLogger("meditation")


class StopRequested(Exception):
    pass


@dataclass
class Result:
    slug: str
    out_dir: Path
    state: str
    video_id: str | None = None
    reasons: list[str] = field(default_factory=list)


def _state(slug: str, state: str, **kw) -> None:
    try:
        import db
        db.set_video_state(slug, state, **kw)
    except Exception as exc:
        logger.debug(f"state update failed: {exc}")


def _notify(text: str) -> None:
    try:
        import telegram_bot as tg
        tg.send(text)
    except Exception:
        pass


def make_slug(theme_key: str, minutes: float, root: Path) -> str:
    base = f"med_{datetime.now().strftime('%Y%m%d')}_{theme_key}_{int(round(minutes))}m"
    slug, n = base, 2
    while (root / slug / "uploaded.txt").exists() or (root / slug / "rejected.json").exists():
        slug, n = f"{base}_{n}", n + 1
    return slug


def run_one(theme: str | None = None, minutes: float | None = None, dry_run: bool = False,
            s=None, slug: str | None = None) -> Result:
    import runcontrol
    import state_store
    from jsonio import atomic_write_json

    s = s or med_settings.load()
    problems = s.validate()
    if problems:
        raise ValueError("meditation settings: " + "; ".join(problems))
    minutes = s.clamp_minutes(minutes)
    duration = minutes * 60.0

    recent = (state_store.load("meditation_recent", {}) or {}).get("themes", [])
    theme_key, th = pick_theme(theme, allowed=s.themes or None, recent=recent)
    slug = slug or make_slug(theme_key, minutes, s.out_root)
    out_dir = s.out_root / slug
    work = out_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
    keyword = f"{th['label']} {med_seo.length_label(minutes)}"
    logger.info(f"Meditation: '{th['label']}' — {minutes:.0f} min → {out_dir}")
    _state(slug, "planned", keyword=keyword)
    stage = "images"

    def _progress(done: int, total: int) -> None:
        if runcontrol.stop_requested(runcontrol.MEDITATION_STOP_FILE):
            raise StopRequested(f"stopped after {done}/{total} segments (resume by running again)")
        if done % 5 == 0 or done == total:
            logger.info(f"Meditation render: {done}/{total} segments")

    try:
        imgs = med_images.collect_images(th, math.ceil(duration / s.seconds_per_image), work / "images", s, slug)
        stage = "music"
        music = med_music.build_soundtrack(th, duration, work, s, slug)
        _state(slug, "voiced")                      # "audio ready" in the shared state machine
        stage = "render"
        video = out_dir / "video.mp4"
        if not video.exists():
            segments = med_render.plan_segments(imgs.paths, duration, s.seconds_per_image, s.motion, s.fade_seconds)
            med_render.render_video(segments, music.path, video, work, s, progress=_progress)
            shutil.rmtree(work / "segments", ignore_errors=True)     # final video exists — free the disk
        _state(slug, "assembled")

        stage = "checks"
        ok, reasons = med_render.check_video(video, duration, s, imgs.paths)
        stage = "seo"
        meta = med_seo.build_metadata(th, minutes, s, slug, imgs.credits, music.library_tracks)
        atomic_write_json(out_dir / "seo.json", meta)
        _state(slug, "seo_done")
        stage = "thumbnail"
        thumb = med_thumb.make_thumbnail(imgs.paths, th["label"], med_seo.length_label(minutes),
                                         out_dir / "thumbnail.jpg")
        _state(slug, "thumbnailed")
        atomic_write_json(out_dir / "manifest.json", {
            "theme": theme_key, "minutes": minutes, "images": [p.name for p in imgs.paths],
            "image_sources": imgs.sources, "library_tracks": music.library_tracks,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        })
        state_store.save("meditation_recent", {"themes": (recent + [theme_key])[-10:]})

        import content_policy
        policy = content_policy.check_text(f"{meta['title']}\n{meta['description']}")
        if not policy.ok:
            ok, reasons = False, reasons + policy.reasons
        if not ok:
            atomic_write_json(out_dir / "held_for_review.json", {"quality_score": None, "reasons": reasons})
            _state(slug, "held")
            _notify(f"⏸ <b>Meditation video held</b>\n{'; '.join(reasons)[:300]}")
            return Result(slug, out_dir, "held", reasons=reasons)
        _state(slug, "gate_passed")

        if dry_run:
            logger.info(f"Meditation dry run complete: {video}")
            return Result(slug, out_dir, "gate_passed")

        stage = "upload"
        from meditation.publish import upload_meditation
        from upload import PublishBlocked
        try:
            video_id = upload_meditation(video, thumb, meta, out_dir, s)
        except PublishBlocked as blocked:
            _state(slug, "held")
            _notify(f"🛑 <b>Meditation upload held</b>\n{blocked}")
            return Result(slug, out_dir, "held", reasons=[str(blocked)])
        pa = out_dir / "publish_at.txt"
        _state(slug, "scheduled", video_id=video_id,
               publish_at=pa.read_text(encoding="utf-8").strip() if pa.exists() else None)
        _notify(f"🧘 <b>Meditation video scheduled</b>\n{meta['title'][:90]}\nhttps://youtu.be/{video_id}")
        return Result(slug, out_dir, "scheduled", video_id=video_id)
    except StopRequested as stop:
        runcontrol.clear_stop(runcontrol.MEDITATION_STOP_FILE)
        logger.warning(f"Meditation: {stop}")
        _state(slug, "failed", error=f"{stage}: {stop}")
        return Result(slug, out_dir, "stopped", reasons=[str(stop)])
    except Exception as exc:
        logger.error(f"Meditation pipeline failed at {stage}: {exc}", exc_info=True)
        _state(slug, "failed", error=f"{stage}: {exc}")
        _notify(f"❌ <b>Meditation pipeline failed</b> at {stage}\n{str(exc)[:300]}")
        return Result(slug, out_dir, "failed", reasons=[f"{stage}: {exc}"])


def run(count: int = 1, theme: str | None = None, minutes: float | None = None,
        dry_run: bool = False) -> list[Result]:
    """Run *count* videos under the meditation run lock."""
    import runcontrol
    if not runcontrol.acquire_run_lock(runcontrol.MEDITATION_LOCK_FILE):
        logger.warning("Another meditation run is in progress — exiting.")
        return []
    runcontrol.clear_stop(runcontrol.MEDITATION_STOP_FILE)
    try:
        results = []
        for _ in range(max(1, count)):
            r = run_one(theme=theme, minutes=minutes, dry_run=dry_run)
            results.append(r)
            if r.state in ("stopped",):
                break
        return results
    finally:
        runcontrol.release_run_lock(runcontrol.MEDITATION_LOCK_FILE)
