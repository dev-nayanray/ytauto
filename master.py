"""
Orchestrates the full YouTube automation pipeline.

Usage
-----
  python master.py                  # 1 video (recommended default for ramp-up)
  python master.py --count 3        # produce 3 videos this run
  python master.py --dry-run        # all stages except the actual YouTube upload
  python master.py --count 5 --dry-run

Stages per keyword
------------------
  research -> script -> voice -> visuals -> assemble -> seo -> thumb -> upload

Each stage is idempotent: if its output file already exists, the stage is
skipped.  A keyword that fails mid-pipeline is logged and skipped; the
remaining keywords continue.
"""
import argparse
import logging

from jsonio import atomic_write_text as _atomic_write_text
import re
import sys
from pathlib import Path

# Bootstrap logging before importing other project modules
from config import MAX_UPLOADS_PER_DAY, OUTPUT_DIR, setup_logging

setup_logging()
logger = logging.getLogger(__name__)

# Minimum keywords the manual queue must have to skip the Viral Score Engine
# this run — see the keyword-selection comment in main() for why this isn't 0.
_QUEUE_REFILL_THRESHOLD = 5


# ── Helpers ────────────────────────────────────────────────────────────────────

def _slugify(text: str) -> str:
    """Shared slug rule — see config.slugify."""
    from config import slugify
    return slugify(text)

def _set_state(slug: str, state: str, **kw) -> None:
    """Best-effort per-video state update (db.VIDEO_STATES) — never breaks a run."""
    try:
        import db
        db.set_video_state(slug, state, **kw)
    except Exception as exc:
        logger.debug(f"state update {slug}->{state} failed: {exc}")


# ── Single-keyword pipeline ────────────────────────────────────────────────────

def _run_keyword(
    keyword: str,
    video_index: int,
    dry_run: bool,
    publish_times: list,
) -> bool | None:
    """
    Run every pipeline stage for *keyword*.
    Returns True on success (incl. held for review), False on failure, None
    when skipped without trying (monthly budget exceeded).
    """
    # Lazy imports so logging is already configured when modules load
    from script import generate_script
    from voice import generate_voice
    from visuals import download_clips
    from assemble import assemble_video
    from seo import generate_seo
    from thumb import create_thumbnail
    from upload import upload_video
    from telegram_bot import (
        notify_stage, notify_video_complete, notify_error,
    )
    # sheets / channel_optimizer / gdrive are optional integrations: imported
    # inside their own try block below so a broken or missing Google client
    # can never stop the video itself from being produced.

    slug = _slugify(keyword)
    out_dir = OUTPUT_DIR / slug
    out_dir.mkdir(parents=True, exist_ok=True)

    sep = "=" * 60
    logger.info(f"\n{sep}")
    logger.info(f"  VIDEO {video_index + 1}: {keyword}")
    logger.info(f"  Dir : {out_dir}")
    logger.info(sep)

    # ── Budget circuit breaker ──────────────────────────────────────────────────
    # v3's engines (Title AI, Hook Optimizer, Thumbnail AI, the Recommendation
    # Engine's per-candidate LLM judge, the multi-stage Script Intelligence
    # pipeline) make far more API calls per video than v1/v2 did.
    # monthly_budget_usd used to be a display-only number; this is the actual
    # enforcement point, checked before every video so a long batch can't
    # silently blow through the budget partway through.
    try:
        from cost_tracker import check_budget
        budget_status = check_budget()
        if not budget_status["within_budget"]:
            logger.error(
                f"Monthly budget exceeded (${budget_status['spent']:.2f} / "
                f"${budget_status['budget']:.2f}) — skipping '{keyword}'. "
                f"Raise channel_settings.monthly_budget_usd to continue."
            )
            try:
                import telegram_bot as _tg
                _tg.send(
                    f"🛑 <b>Monthly budget exceeded</b>\n"
                    f"Spent ${budget_status['spent']:.2f} of ${budget_status['budget']:.2f} "
                    f"({budget_status['pct_used']:.0f}%)\n\n"
                    f"Skipped: <i>{_tg.esc(keyword[:60])}</i>\n"
                    f"Raise the budget in the dashboard's Settings to continue."
                )
            except Exception:
                pass
            return None   # skipped, not failed — the keyword stays queued untouched
    except Exception as exc:
        logger.debug(f"Budget check unavailable, continuing: {exc}")

    _set_state(slug, "planned", keyword=keyword)
    stage = "script"
    try:
        # research stage already done in main() — notify start of this keyword
        notify_stage(keyword, "research", 1)

        # ── 1. Script ──────────────────────────────────────────────────────────
        script_path = out_dir / "script.txt"
        generate_script(keyword, script_path)
        _set_state(slug, "scripted")
        notify_stage(keyword, "script", 2)
        stage = "voice"

        # ── 2. Voice ───────────────────────────────────────────────────────────
        voice_path = out_dir / "voice.mp3"
        generate_voice(script_path, voice_path)
        _set_state(slug, "voiced")
        notify_stage(keyword, "voice", 3)
        stage = "visuals/assemble"

        # ── 3+4. Visuals + Assemble — Dynamic Visual Engine ────────────────────
        # v3: builds a per-segment plan from the script's own [VISUAL:] cues
        # and downloads one distinct clip per segment instead of one flat
        # pool looped for the whole video (root cause #2 in the v2 audit —
        # this was the single biggest retention killer for anyone who did
        # click). Falls back completely to the original flat download +
        # looped assembly if the plan can't be built (e.g. no
        # ANTHROPIC_API_KEY) or comes back too sparse to trust — the video
        # must always get made even if the smarter path isn't available.
        video_path = out_dir / "video.mp4"
        work_dir = out_dir / "work"
        clips_dir = out_dir / "clips"
        assembled = False

        visual_coverage_ratio = None
        try:
            from visual_planner import build_visual_plan
            from visuals import download_clips_for_plan
            from assemble import assemble_video_from_plan

            script_text = script_path.read_text(encoding="utf-8")
            plan = build_visual_plan(script_text, keyword, slug=slug)
            if plan:
                plan = download_clips_for_plan(plan, clips_dir / "segments")
                visual_coverage_ratio = sum(1 for s in plan if s.get("clip_path")) / len(plan)
                notify_stage(keyword, "visuals", 4)
                assembled = assemble_video_from_plan(plan, voice_path, video_path, work_dir)
                if assembled:
                    notify_stage(keyword, "assemble", 5)
        except Exception as exc:
            logger.warning(f"Dynamic Visual Engine failed for '{keyword}', falling back to flat assembly: {exc}")

        if not assembled:
            clips = download_clips(keyword, clips_dir)
            if not clips:
                logger.error(f"No Pexels clips available for '{keyword}'. Skipping keyword.")
                return False
            notify_stage(keyword, "visuals", 4)
            assemble_video(clips, voice_path, video_path, work_dir)
            notify_stage(keyword, "assemble", 5)

        _set_state(slug, "assembled")
        stage = "seo"

        # ── 5. SEO metadata ────────────────────────────────────────────────────
        seo_path = out_dir / "seo.json"
        seo = generate_seo(keyword, script_path, seo_path)
        _set_state(slug, "seo_done")
        notify_stage(keyword, "seo", 6)
        stage = "thumbnail"

        # ── 6. Thumbnail ───────────────────────────────────────────────────────
        thumb_path = out_dir / "thumbnail.jpg"
        create_thumbnail(video_path, seo["title"], thumb_path)
        _set_state(slug, "thumbnailed")
        notify_stage(keyword, "thumbnail", 7)
        stage = "quality gate"

        # ── 6.5. Quality Gate — blocking ────────────────────────────────────────
        # v3: a video NEVER auto-publishes below threshold on topic score,
        # title score, thumbnail score, hook score, script uniqueness,
        # visual sync, predicted CTR, predicted retention, or overall
        # quality (root cause #6 in the v2 audit — v1/v2 had no gate at all,
        # only a post-hoc audit after upload). A failing or errored gate
        # holds the video for human review instead of uploading — it still
        # gets fully produced, just not published, and the dashboard /
        # Telegram bot (Human Approval Dashboard) can approve it manually.
        if not dry_run:
            from quality_gate import run_gate, MIN_QUALITY_SCORE as _qg_min
            gate = run_gate(slug, keyword, script_path, visual_coverage_ratio=visual_coverage_ratio)
            if not gate.passed:
                held_path = out_dir / "held_for_review.json"
                import json as _json
                _atomic_write_text(held_path, _json.dumps({
                    "quality_score": gate.quality_score, "scores": gate.scores,
                    "reasons": gate.reasons,
                }, indent=2, ensure_ascii=False))
                try:
                    import telegram_bot as _tg
                    _tg.send(
                        f"⏸ <b>Held for review</b> — quality gate did not pass\n\n"
                        f"🔑 {_tg.esc(keyword[:60])}\n"
                        f"📊 Quality score: <b>{gate.quality_score}</b> (min {_qg_min})\n"
                        f"❗ {_tg.esc('; '.join(gate.reasons) or 'see dashboard for details')}\n\n"
                        f"Approve from the dashboard to publish anyway, or let it stay unpublished."
                    )
                except Exception:
                    pass
                _set_state(slug, "held")
                logger.warning(f"'{keyword}' held for review — not uploading. See {held_path}")
                return True
            _set_state(slug, "gate_passed")
        stage = "upload"

        # ── 7. Upload (skipped in dry-run) ─────────────────────────────────────
        video_id = None
        if dry_run:
            logger.info("[DRY-RUN] Skipping YouTube upload.")
        else:
            # The daily cap, review/rejection checks and publish-day
            # scheduling are all enforced inside upload_video() (the single
            # publish guard shared with the dashboard and Telegram). In
            # "scheduled" mode a full day pushes the video to the next free
            # day instead of refusing; in immediate modes it raises
            # PublishBlocked and the video stays produced but unpublished.
            if video_index >= len(publish_times):
                logger.warning("Publish schedule exhausted — skipping upload.")
                return True
            from upload import PublishBlocked
            try:
                video_id = upload_video(
                    video_path=video_path,
                    thumbnail_path=thumb_path,
                    seo={**seo, "keyword": keyword},
                    publish_at=publish_times[video_index],
                    output_dir=out_dir,
                )
            except PublishBlocked as blocked:
                _set_state(slug, "held")
                logger.warning(f"Upload held for '{keyword}': {blocked}")
                try:
                    import telegram_bot as _tg
                    _tg.send(
                        f"🛑 <b>Upload held</b>\n🔑 {_tg.esc(keyword[:60])}\n"
                        f"{_tg.esc(str(blocked))}\n"
                        f"The video is fully produced — approve/upload it from the dashboard later."
                    )
                except Exception:
                    pass
                return True
            notify_video_complete(keyword, seo.get("title", keyword), video_id,
                                  thumbnail_path=thumb_path)
            try:
                import db as _db
                _db.mark_idea_produced(keyword)
                _set_state(slug, "scheduled", keyword=keyword, video_id=video_id,
                           publish_at=(out_dir / "publish_at.txt").read_text(encoding="utf-8").strip()
                           if (out_dir / "publish_at.txt").exists() else None)
            except Exception as exc:
                logger.debug(f"Could not mark idea produced: {exc}")

        # ── 8. Google Drive full backup + Sheets sync + rank audit ─────────────
        try:
            from gdrive import backup_full_folder
            from sheets import sync_video
            from channel_optimizer import run_full_audit
            from telegram_bot import notify_drive_backup
            folder_url = backup_full_folder(out_dir, keyword)
            notify_drive_backup(keyword, folder_url)
            # Sync to Google Sheets + run SEO audit
            audit = run_full_audit(out_dir, keyword, video_id if not dry_run else None)
            sync_video(keyword, out_dir, drive_folder_url=folder_url, rank=audit.get("rank"))
        except Exception as exc:
            logger.warning(f"Drive/Sheets/rank failed: {exc}")

        return True

    except Exception as exc:
        logger.error(
            f"Pipeline failed for '{keyword}' at stage {stage}: {exc}",
            exc_info=True,
        )
        _set_state(slug, "failed", error=f"{stage}: {exc}")
        notify_error(keyword, "pipeline", str(exc))
        return False


# ── Entry point ────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Faceless YouTube automation pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--count",
        type=int,
        default=1,
        metavar="N",
        help=(
            "Number of videos to produce this run (default: 1). "
            "Recommended: keep at 1 for the first two weeks to let the channel "
            "warm up before YouTube's algorithm starts distributing content. "
            "Capped at 1 to 5 (MAX_UPLOADS_PER_DAY enforced separately)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run all stages except the YouTube upload.",
    )
    args = parser.parse_args()

    count = max(1, min(args.count, MAX_UPLOADS_PER_DAY, 5))
    dry_run: bool = args.dry_run

    logger.info(f"Master pipeline starting  count={count}  dry_run={dry_run}")

    from config import validate_config
    problems = validate_config(for_pipeline=True)
    for level, msg in problems:
        (logger.error if level == "error" else logger.warning)(f"Config: {msg}")
    if any(level == "error" for level, _ in problems):
        logger.critical("Fix the configuration errors above (.env / channel settings) — not starting.")
        sys.exit(2)

    # One run at a time, no matter which scheduler started it.
    import runcontrol
    if not runcontrol.acquire_run_lock():
        logger.warning(f"Another pipeline run is in progress (PID {runcontrol.lock_holder()}) — exiting.")
        sys.exit(0)
    import atexit
    atexit.register(runcontrol.release_run_lock)   # safety net if the process is killed mid-way
    runcontrol.clear_stop()   # a stale STOP from an earlier run must not cancel this one
    try:
        _run_locked(count, dry_run)
    finally:
        runcontrol.release_run_lock()


def _run_locked(count: int, dry_run: bool) -> None:
    """Everything after the run lock is taken (preflight, keywords, videos)."""
    import runcontrol

    # Don't produce anything while the LLM engines can't work. The alert is
    # sent by cost_tracker at most once per 12 h, not on every run.
    from cost_tracker import anthropic_preflight
    llm_ok, llm_reason = anthropic_preflight()
    if not llm_ok:
        logger.critical(f"Not producing videos: {llm_reason}")
        if "not set" in llm_reason:
            try:
                import telegram_bot as _tg
                _tg.send(f"🛑 <b>Pipeline not started</b>\n{_tg.esc(llm_reason)}")
            except Exception:
                pass
        sys.exit(2)

    # ── Keyword selection: queue first, then research ─────────────────────────
    # v3: the Viral Score Engine (recommend.py) only ever runs as a side
    # effect of research.py being invoked — and research.py was previously
    # only invoked when the queue had fewer than `count` items. A queue that
    # always had >= count items (even a stale, months-old backlog) meant
    # recommend.py had *never* actually run in production: db.ideas stayed
    # permanently empty and the Growth Intelligence layer had nothing to
    # report ("what should I publish tomorrow" etc. all returned null).
    # Research/scoring now also runs whenever the queue is running low
    # (below _QUEUE_REFILL_THRESHOLD, not just empty), so the queue gets
    # topped up with freshly-scored ideas well before fully draining —
    # keeping the intelligence layer continuously fed instead of dormant.
    # Keywords are only *peeked* here — they leave the queue when their video
    # is produced (complete_keyword) and are re-queued with an attempt count
    # when a run fails (record_failure). Previously they were popped before
    # the pipeline ran, so any failure lost the topic for good.
    try:
        from keywords_queue import add_keywords, load_queue, peek_keywords

        queued = load_queue()
        if len(queued) >= count and len(queued) >= _QUEUE_REFILL_THRESHOLD:
            keywords = peek_keywords(count)
            logger.info(f"Using {count} keyword(s) from queue ({len(queued)} queued, above refill threshold): {keywords}")
        else:
            from_queue = peek_keywords(min(len(queued), count))
            needed     = count - len(from_queue)
            from research import get_trending_keywords
            researched = [k for k in get_trending_keywords(count=max(5, needed * 2))
                          if k.lower() not in {q.lower() for q in from_queue}]
            keywords   = from_queue + researched[:needed]
            # Research scores (and marks as used) up to 10 topics but only
            # `needed` are produced now — queue the rest instead of discarding
            # topics whose scoring was already paid for.
            extras = researched[needed:]
            if extras:
                n_added = add_keywords(extras, added_by="research")
                logger.info(f"Queued {n_added} extra researched keyword(s) for later runs: {extras}")
            if from_queue:
                logger.info(f"Queue supplied: {from_queue}; Viral Score Engine supplied: {researched[:needed]}")
            else:
                logger.info(f"Queue low/empty — Viral Score Engine supplied: {keywords}")
    except Exception as exc:
        logger.critical(f"Keyword selection failed — cannot continue: {exc}", exc_info=True)
        sys.exit(1)

    # ── Publish schedule ───────────────────────────────────────────────────────
    publish_times = []
    if not dry_run:
        from upload import get_publish_schedule

        publish_times = get_publish_schedule(count)
        for i, pt in enumerate(publish_times):
            logger.info(f"  Video {i + 1} scheduled for {pt.strftime('%Y-%m-%d %H:%M UTC')}")

    # ── Notify pipeline start ──────────────────────────────────────────────────
    try:
        from telegram_bot import notify_pipeline_start
        notify_pipeline_start(count)
    except Exception:
        pass

    # ── Per-keyword pipeline ───────────────────────────────────────────────────
    from keywords_queue import complete_keyword, record_failure
    successes = 0
    for i, kw in enumerate(keywords[:count]):
        if runcontrol.stop_requested():
            logger.warning(f"Stop requested — not starting the remaining {count - i} video(s).")
            runcontrol.clear_stop()
            break
        ok = _run_keyword(kw, i, dry_run, publish_times)
        if ok is None:
            continue
        if ok:
            successes += 1
            complete_keyword(kw)
        else:
            still_queued = record_failure(kw, "pipeline failed — see log.txt")
            logger.warning(f"'{kw}' failed; {'re-queued for a later run' if still_queued else 'dropped after repeated failures'}")

    if not dry_run:
        try:
            from upload import post_publish_tasks
            post_publish_tasks()
        except Exception as exc:
            logger.debug(f"Post-publish tasks skipped: {exc}")

    logger.info(f"\nPipeline complete: {successes}/{count} video(s) succeeded.")
    if successes < count:
        sys.exit(1)  # non-zero exit lets run.bat / Task Scheduler detect failures


if __name__ == "__main__":
    main()
