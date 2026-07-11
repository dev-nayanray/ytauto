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
    """Convert a keyword to a filesystem-safe directory name."""
    text = re.sub(r"[^\w\s-]", "", text.lower())
    text = re.sub(r"[\s]+", "_", text.strip())
    return text[:60]


def _uploads_today() -> int:
    """
    Count videos actually uploaded today (UTC), by uploaded.txt's file mtime.
    This is the real enforcement point for MAX_UPLOADS_PER_DAY across every
    invocation of master.py — see the comment at its call site for why a
    per-process count alone wasn't enough.
    """
    from datetime import datetime, timezone
    if not OUTPUT_DIR.exists():
        return 0
    today = datetime.now(timezone.utc).date()
    count = 0
    for d in OUTPUT_DIR.iterdir():
        if not d.is_dir():
            continue
        sentinel = d / "uploaded.txt"
        if sentinel.exists():
            mtime = datetime.fromtimestamp(sentinel.stat().st_mtime, tz=timezone.utc).date()
            if mtime == today:
                count += 1
    return count


# ── Single-keyword pipeline ────────────────────────────────────────────────────

def _run_keyword(
    keyword: str,
    video_index: int,
    dry_run: bool,
    publish_times: list,
) -> bool:
    """
    Run every pipeline stage for *keyword*.
    Returns True on success, False if the keyword must be skipped.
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
    from sheets import sync_video
    from channel_optimizer import run_full_audit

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
                    f"Skipped: <i>{keyword[:60]}</i>\n"
                    f"Raise the budget in the dashboard's Settings to continue."
                )
            except Exception:
                pass
            return False
    except Exception as exc:
        logger.debug(f"Budget check unavailable, continuing: {exc}")

    try:
        # research stage already done in main() — notify start of this keyword
        notify_stage(keyword, "research", 1)

        # ── 1. Script ──────────────────────────────────────────────────────────
        script_path = out_dir / "script.txt"
        generate_script(keyword, script_path)
        notify_stage(keyword, "script", 2)

        # ── 2. Voice ───────────────────────────────────────────────────────────
        voice_path = out_dir / "voice.mp3"
        generate_voice(script_path, voice_path)
        notify_stage(keyword, "voice", 3)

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

        # ── 5. SEO metadata ────────────────────────────────────────────────────
        seo_path = out_dir / "seo.json"
        seo = generate_seo(keyword, script_path, seo_path)
        notify_stage(keyword, "seo", 6)

        # ── 6. Thumbnail ───────────────────────────────────────────────────────
        thumb_path = out_dir / "thumbnail.jpg"
        create_thumbnail(video_path, seo["title"], thumb_path)
        notify_stage(keyword, "thumbnail", 7)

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
            from quality_gate import run_gate
            gate = run_gate(slug, keyword, script_path, visual_coverage_ratio=visual_coverage_ratio)
            if not gate.passed:
                held_path = out_dir / "held_for_review.json"
                import json as _json
                held_path.write_text(_json.dumps({
                    "quality_score": gate.quality_score, "scores": gate.scores,
                    "reasons": gate.reasons,
                }, indent=2, ensure_ascii=False), encoding="utf-8")
                try:
                    import telegram_bot as _tg
                    _tg.send(
                        f"⏸ <b>Held for review</b> — quality gate did not pass\n\n"
                        f"🔑 {keyword[:60]}\n"
                        f"📊 Quality score: <b>{gate.quality_score}</b> (min {60})\n"
                        f"❗ {'; '.join(gate.reasons) or 'see dashboard for details'}\n\n"
                        f"Approve from the dashboard to publish anyway, or let it stay unpublished."
                    )
                except Exception:
                    pass
                logger.warning(f"'{keyword}' held for review — not uploading. See {held_path}")
                return True

        # ── 7. Upload (skipped in dry-run) ─────────────────────────────────────
        video_id = None
        if dry_run:
            logger.info("[DRY-RUN] Skipping YouTube upload.")
        else:
            # Real daily cap, enforced across ALL invocations of master.py —
            # not just within one run's loop. MAX_UPLOADS_PER_DAY previously
            # only capped `count` inside a single process (main()'s
            # `min(args.count, MAX_UPLOADS_PER_DAY, 5)`); nothing stopped
            # separate manual/scheduled runs on the same calendar day from
            # each uploading 1 more. A real channel on this system hit 17
            # separate uploads in a single day this way — exactly the
            # same-day-mass-upload pattern that reads as spam to YouTube's
            # new-channel classifiers.
            uploaded_today = _uploads_today()
            if uploaded_today >= MAX_UPLOADS_PER_DAY:
                logger.warning(
                    f"Daily upload cap reached ({uploaded_today}/{MAX_UPLOADS_PER_DAY} today) — "
                    f"holding '{keyword}' instead of uploading. The video is fully produced; "
                    f"it will upload on a future run once the cap resets tomorrow."
                )
                try:
                    import telegram_bot as _tg
                    _tg.send(
                        f"🛑 <b>Daily upload cap reached</b> ({uploaded_today}/{MAX_UPLOADS_PER_DAY})\n"
                        f"🔑 {keyword[:60]}\n"
                        f"Video is fully produced but not uploaded today — it will go out "
                        f"on a future run once the cap resets."
                    )
                except Exception:
                    pass
                return True
            if video_index >= len(publish_times):
                logger.warning("Publish schedule exhausted — skipping upload.")
                return True
            video_id = upload_video(
                video_path=video_path,
                thumbnail_path=thumb_path,
                seo=seo,
                publish_at=publish_times[video_index],
                output_dir=out_dir,
            )
            notify_video_complete(keyword, seo.get("title", keyword), video_id,
                                  thumbnail_path=thumb_path)

        # ── 8. Google Drive full backup + Sheets sync + rank audit ─────────────
        try:
            from gdrive import backup_full_folder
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
            f"Pipeline failed for '{keyword}': {exc}",
            exc_info=True,
        )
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

    count = min(args.count, MAX_UPLOADS_PER_DAY, 5)
    dry_run: bool = args.dry_run

    logger.info(f"Master pipeline starting  count={count}  dry_run={dry_run}")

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
    try:
        from keywords_queue import load_queue, pop_keywords

        queued = load_queue()
        if len(queued) >= count and len(queued) >= _QUEUE_REFILL_THRESHOLD:
            keywords = pop_keywords(count)
            logger.info(f"Using {count} keyword(s) from queue ({len(queued)} left, above refill threshold): {keywords}")
        else:
            from_queue = pop_keywords(min(len(queued), count))
            needed     = count - len(from_queue)
            from research import get_trending_keywords
            researched = get_trending_keywords(count=max(5, needed * 2))
            keywords   = from_queue + researched[:needed]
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
    successes = 0
    for i, kw in enumerate(keywords[:count]):
        ok = _run_keyword(kw, i, dry_run, publish_times)
        if ok:
            successes += 1

    logger.info(f"\nPipeline complete: {successes}/{count} video(s) succeeded.")
    if successes < count:
        sys.exit(1)  # non-zero exit lets run.bat / Task Scheduler detect failures


if __name__ == "__main__":
    main()
