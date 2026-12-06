"""
Meditation pipeline: one call produces (and optionally uploads) one video.

  research (Claude) → script (Claude) → motion scenes → music → visual loop →
  assemble → quality check → SEO (Claude) → thumbnail → scheduled upload

Claude decides what each video is: theme, angle, scenes and colours, music
recipe, chapters, thumbnail words and title (meditation/director.py). Without
an API key a local planner fills the same plan, so the pipeline always runs.
Live stage status is written to <output>/_current_run.json for the dashboard.

Every stage is resumable: re-running the same video reuses finished images,
the soundtrack, rendered segments and the final video. Per-video state is
recorded in the same database as the main channel (slugs start with "med_").
"""
from __future__ import annotations

import logging
import math
import os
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
from meditation.themes import THEMES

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


def _esc(value) -> str:
    """Error text like '<HttpError 400 ...>' must not be read as HTML by Telegram."""
    import html
    return html.escape(str(value), quote=False)


def _notify(text: str) -> None:
    try:
        import telegram_bot as tg
        tg.send(text)
    except Exception:
        pass


def make_slug(theme_key: str, minutes: float, root: Path) -> str:
    base = f"med_{datetime.now().strftime('%Y%m%d')}_{theme_key}_{int(round(minutes))}m"
    slug, n = base, 2
    while (root / slug).exists():
        slug, n = f"{base}_{n}", n + 1
    return slug


# ── live progress (read by the dashboard) ───────────────────────────────────────

STAGES = [
    ("research", "Research"), ("script", "Script"), ("motion", "Motion scenes"), ("music", "Music"),
    ("visual", "Visual loop"), ("assemble", "Assemble"), ("checks", "Quality check"), ("seo", "SEO"),
    ("thumbnail", "Thumbnail"), ("upload", "Upload"),
]


class Progress:
    """Stage-by-stage status, written to <out_root>/_current_run.json and <video>/progress.json."""

    def __init__(self, root: Path, dry_run: bool):
        self.root, self.out_dir = root, None
        self.data = {"slug": None, "dry_run": dry_run, "started": datetime.now().isoformat(timespec="seconds"),
                     "finished": None, "state": "running", "current": None,
                     "stages": [{"key": k, "label": lb, "status": "pending", "by": None, "detail": "",
                                 "t0": None, "t1": None} for k, lb in STAGES]}

    def _st(self, key):
        return next(x for x in self.data["stages"] if x["key"] == key)

    def attach(self, slug: str, out_dir: Path) -> None:
        self.data["slug"], self.out_dir = slug, out_dir
        self._write()

    def start(self, key: str, by: str | None = None, detail: str = "") -> None:
        st = self._st(key)
        st.update(status="running", by=by, detail=detail, t0=datetime.now().isoformat(timespec="seconds"))
        self.data["current"] = key
        logger.info(f"> {st['label']}{' - ' + detail if detail else ''}")
        self._write()

    def done(self, key: str, detail: str = "", by: str | None = None, status: str = "done") -> None:
        st = self._st(key)
        st.update(status=status, detail=detail or st["detail"], t1=datetime.now().isoformat(timespec="seconds"))
        if by:
            st["by"] = by
        logger.info(f"OK {st['label']}{' - ' + st['detail'] if st['detail'] else ''}"
                    f"{' (by Claude)' if st['by'] == 'claude' else ''}")
        self._write()

    def finish(self, state: str) -> None:
        for st in self.data["stages"]:
            if st["status"] == "running":
                st["status"] = "failed" if state in ("failed", "stopped") else "done"
        self.data.update(state=state, current=None, finished=datetime.now().isoformat(timespec="seconds"))
        self._write()

    def _write(self) -> None:
        from jsonio import atomic_write_json
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.root / "_current_run.json", self.data)
            if self.out_dir:
                atomic_write_json(self.out_dir / "progress.json", self.data)
        except Exception as exc:
            logger.debug(f"progress write failed: {exc}")


def quality_report(out_dir: Path, s, plan: dict | None, meta: dict | None, thumb_pick: dict | None = None) -> dict:
    """
    What this video is made of, for the dashboard and for checking quality later: every real clip's
    source resolution, beauty score and subject, the final picture, and the script / SEO / thumbnail
    results. Saved as quality_report.json.
    """
    from jsonio import atomic_write_json, read_json
    choices = read_json(out_dir / "work" / "footage" / "choices.json", default={}) or {}
    clips = []
    for k in sorted((k for k in choices if str(k).isdigit() and isinstance(choices[k], dict)), key=int):
        c = choices[k]
        from meditation.footage import describe_choice
        clips.append({"shot": int(k) + 1, "source": c.get("source"), "width": c.get("width"),
                      "height": c.get("height"), "native": int(c.get("height") or 0) >= s.height
                      or bool(c.get("local_path")), "vision_score": c.get("vision_score"),
                      "subject": describe_choice(c), "parallax_3d": bool(c.get("parallax"))})
    video = out_dir / "video.mp4"
    final = {}
    if video.exists():
        try:
            from meditation.render import probe
            info = probe(video) or {}
            dur = float(info.get("duration") or 0)
            final = {"width": info.get("width"), "height": info.get("height"), "minutes": round(dur / 60, 1),
                     "size_gb": round(video.stat().st_size / 1e9, 2),
                     "avg_mbps": round(video.stat().st_size * 8 / dur / 1e6, 1) if dur else None}
        except Exception as exc:
            final = {"error": str(exc)[:120]}
    scores = [float(c["vision_score"]) for c in clips if c.get("vision_score") is not None]
    report = {
        "clips": clips,
        "summary": {"clips": len(clips), "native_resolution": sum(c["native"] for c in clips),
                    "parallax_3d": sum(c["parallax_3d"] for c in clips),
                    "avg_vision_score": round(sum(scores) / len(scores), 1) if scores else None,
                    "target": f"{s.width}x{s.height}", "bitrate_cap_mbps": s.effective_maxrate_mbps},
        "final": final,
        "script": (plan or {}).get("review"),
        "place": (plan or {}).get("place"),
        "seo_score": (meta or {}).get("seo_score"),
        "thumbnail": thumb_pick,
    }
    try:
        atomic_write_json(out_dir / "quality_report.json", report)
    except OSError as exc:
        logger.debug(f"quality report not saved: {exc}")
    return report


def _recent_videos(root: Path, limit: int = 15) -> list[dict]:
    from jsonio import read_json
    if not root.exists():
        return []
    dirs = sorted((d for d in root.iterdir() if d.is_dir() and d.name.startswith("med_")),
                  key=lambda d: d.stat().st_mtime)[-limit:]
    out = []
    for d in dirs:
        man = read_json(d / "manifest.json", default={}) or {}
        seo = read_json(d / "seo.json", default={}) or {}
        out.append({"theme": man.get("theme"), "title": seo.get("title") or man.get("angle") or d.name})
    return out


def run_one(theme: str | None = None, minutes: float | None = None, dry_run: bool = False,
            s=None, slug: str | None = None, brief: dict | None = None) -> Result:
    """One video. *brief* is the user's custom theme for this run:
    {"text": "Kyoto temple garden in rain", "mood": "night", "purpose": "sleep", "clips": 24} (all optional)."""
    import runcontrol
    import state_store
    from jsonio import atomic_write_json, read_json
    from meditation import custom, director

    s = s or med_settings.load()
    problems = s.validate()
    if problems:
        raise ValueError("meditation settings: " + "; ".join(problems))
    minutes = s.clamp_minutes(minutes)
    brief = custom.clean_brief(brief)
    if brief and brief.get("text") and not theme:
        theme = custom.base_theme(brief)        # the closest built-in theme lends its sound and style
    if slug is None:                         # resume a stopped / failed run instead of starting over
        cur = read_json(s.out_root / "_current_run.json", default=None) or {}
        prev = s.out_root / str(cur.get("slug") or "")
        if (cur.get("state") in ("failed", "stopped") and cur.get("slug") and (prev / "plan.json").exists()
                and not (prev / "uploaded.txt").exists() and not (prev / "rejected.json").exists()):
            saved = read_json(prev / "plan.json", default={}) or {}
            same_brief = not brief or (saved.get("concept") or {}).get("custom") == brief
            if (not theme or saved.get("concept", {}).get("theme") == theme) and same_brief:
                slug, minutes = cur["slug"], float(saved.get("minutes") or minutes)
                logger.info(f"Resuming the unfinished video {slug}")
    duration = minutes * 60.0
    prog = Progress(s.out_root, dry_run)
    stage = "research"
    try:
        clean_finished_work(s.out_root, skip=slug)
    except Exception as exc:
        logger.debug(f"work cleanup skipped: {exc}")
    if not (slug and (s.out_root / slug / "video.mp4").exists()):
        # Final video + the temporary loop parts at their peak (~2.5 loops of ~12 min).
        rate_gb_min = TYPICAL_MBPS.get(s.resolution, 12.0) * 60 / 8 / 1000
        need = estimate_video_gb(s.resolution, minutes) + rate_gb_min * 12 * 2.5
        have = free_gb(s.out_root)
        if have < need:
            msg = (f"Not enough disk space for a {minutes:.0f}-minute {s.resolution} video: about {need:.0f} GB "
                   f"is needed, {have:.1f} GB is free. Choose a lower resolution or a shorter length, or free "
                   "some space, then try again.")
            logger.error(msg)
            prog.start("research")
            prog.done("research", msg, status="failed")
            prog.finish("failed")
            _notify(f"💾 <b>Meditation video not started</b>\n{_esc(msg)}")
            return Result(slug or "", s.out_root, "failed", reasons=[msg])

    def _check_stop(what: str = "") -> None:
        if runcontrol.stop_requested(runcontrol.MEDITATION_STOP_FILE):
            raise StopRequested(f"stopped during {stage}{' ' + what if what else ''} (resume by running again)")

    out_dir = None
    try:
        # 1-2. research + script (Claude); reused when resuming an existing video
        saved = read_json(s.out_root / slug / "plan.json", default=None) if slug else None
        plan, p_by = None, None
        claude_ok, why = director.claude_status(s)
        if saved and saved.get("concept"):
            concept, c_by = saved["concept"], saved.get("concept_by")
            brief = brief or concept.get("custom")
            prog.start("research")
            prog.done("research", "reused from the earlier run", by=c_by)
            if saved.get("plan"):
                plan, p_by = saved["plan"], saved.get("plan_by")
                prog.start("script")
                prog.done("script", "reused from the earlier run", by=p_by)
        else:
            prog.start("research", by="claude" if claude_ok else "local",
                       detail="Claude is researching trends" if claude_ok else f"local planner ({why})")
            recent = _recent_videos(s.out_root)
            concept, c_by = director.research(s, recent, slug or "med_research", theme=theme, minutes=minutes,
                                              **({"brief": brief} if brief else {}))
            if brief:
                concept["custom"] = brief
            prog.done("research", f"{THEMES[concept['theme']]['label']}: {concept['angle']}", by=c_by)
        if brief and brief.get("clips"):
            s.scenic_clips_count = int(brief["clips"])   # this run only; the saved settings stay as they are
        # The video gets its folder as soon as the research exists, so a stop or crash from here on
        # resumes with the same research instead of paying for it again (it used to end with slug None).
        slug = slug or make_slug(concept["theme"], minutes, s.out_root)
        try:
            import cost_tracker
            cost_tracker.set_default_slug(slug)      # e.g. footage Vision checks count toward this video
        except Exception:
            pass
        out_dir = s.out_root / slug
        work = out_dir / "work"
        work.mkdir(parents=True, exist_ok=True)
        prog.attach(slug, out_dir)
        if plan is None:
            atomic_write_json(out_dir / "plan.json", {"concept": concept, "concept_by": c_by, "plan": None,
                                                      "minutes": minutes})
            _check_stop()
            stage = "script"
            prog.start("script", by="claude" if claude_ok else "local")
            plan, p_by = director.write_script(concept, minutes, s, slug)
            review = plan.get("review") or {}
            prog.done("script", (f"{plan['place']}: " if plan.get("place") else "")
                      + f"{len(plan['scenes'])} shots"
                      + (f", editor score {review['score']}/100" if review.get("score") is not None else ""),
                      by=p_by)
        th = custom.apply_to_theme(director.sound_recipe(concept, plan), brief)
        if brief and brief.get("text"):
            th["brief"] = brief["text"]
        theme_key = concept["theme"]
        atomic_write_json(out_dir / "plan.json", {"concept": concept, "concept_by": c_by, "plan": plan,
                                                  "plan_by": p_by, "minutes": minutes})
        keyword = f"{concept.get('angle') or th['label']} {med_seo.length_label(minutes)}"
        logger.info(f"Meditation: '{concept.get('angle')}' - {minutes:.0f} min -> {out_dir}")
        _state(slug, "planned", keyword=keyword)

        video = out_dir / "video.mp4"
        credits, previews, sources = [], [], []
        preview_scores: dict[str, float] = {}
        fmt = plan.get("format_style") or director.resolve_format_style(theme_key, s)
        quran_pkg = None
        music = None
        mode_used = "quran" if fmt == "quran_recitation" else s.visual_mode
        hero_loop_for_short: Path | None = None
        soundtrack_for_short: Path | None = None

        if fmt == "quran_recitation":
            # 3Q. Dedicated Quran Recitation mode: authentic Qari audio + ayah-synced Arabic/English subtitles.
            from meditation import footage as med_footage
            from meditation import quran as med_quran
            stage = "motion"
            prog.start("motion", detail=f"collecting verified {s.resolution} background scenes for Quran recitation")
            clips = []
            if video.exists():
                previews = sorted((work / "footage").glob("*_loop_*.jpg")) or sorted((work / "scenes").glob("*.jpg"))
                sources = ["pexels_video"] if (work / "footage").exists() else ["animated"]
                prog.done("motion", "reused")
            else:
                try:
                    got = med_footage.collect_footage(plan, th, work, s, _check_stop, seed=slug, theme_key=theme_key)
                    clips, previews, credits = got.clips, got.previews, got.credits
                    preview_scores = got.scores
                    sources = got.sources or ["pexels_video"]
                    prog.done("motion", f"{len(got.previews)} verified scene(s)"
                              + (f", {got.parallax} with 3D camera move" if getattr(got, "parallax", 0) else ""))
                except med_footage.FootageUnavailable as exc:
                    logger.warning(f"Quran background footage unavailable ({exc}) — using animated scenes")
                    clips = _render_scenes(plan, work, slug, _check_stop)
                    previews = sorted((work / "scenes").glob("*.jpg"))
                    sources = ["animated"]
                    prog.done("motion", f"{len(clips)} animated scene(s)")
            _check_stop()
            stage = "music"
            prog.start("music", detail="fetching Qari recitation audio + generating Arabic/English ayah subtitles")
            quran_pkg = med_quran.build_quran_package(
                s.quran_surah, s.quran_reciter, work, s, target_seconds=duration, seed=slug
            )
            _state(slug, "voiced")
            duration = quran_pkg.duration_s
            minutes = max(1.0, round(duration / 60.0, 1))
            credits = list(credits) + list(quran_pkg.credits)
            soundtrack_for_short = quran_pkg.audio_path
            prog.done("music", f"{quran_pkg.surah_name} by {quran_pkg.reciter_name} ({quran_pkg.ayah_count} ayahs)")
            _check_stop()
            stage = "visual"
            prog.start("visual")
            loop = work / f"loop_quran_{s.width}x{s.height}.mp4"
            if not video.exists() and not loop.exists():
                cyc = med_render.build_scene_loop(clips, loop, work, s, format_style="deep_sleep_music")
                prog.done("visual", f"{cyc / 60:.1f} min seamless cycle")
            else:
                prog.done("visual", "reused")
            hero_loop_for_short = loop
            _free_intermediates(work)
            stage = "assemble"
            prog.start("assemble", detail="burning ayah subtitles + muxing recitation")
            if not video.exists():
                med_render.mux_loop(loop, quran_pkg.audio_path, duration, video, s=s,
                                    subtitles_ass=quran_pkg.ass_path)
            prog.done("assemble", f"{minutes:.1f} min Quran video")
        elif s.visual_mode in ("footage", "animated"):
            # 3. motion: real filmed footage per scene, or paint every scene in code (in parallel)
            stage = "motion"
            clips, mode_used = [], "animated"
            if s.visual_mode == "footage":
                from meditation import footage as med_footage
                prog.start("motion", detail=f"finding verified {s.resolution} footage for {len(plan['scenes'])} scenes")
                if video.exists():
                    previews, sources, mode_used = sorted((work / "footage").glob("*_loop_*.jpg")), ["pexels_video"], "footage"
                    from jsonio import read_json as _rj
                    saved_choices = _rj(work / "footage" / "choices.json", default={}) or {}
                    credits = [c.get("credit") for c in saved_choices.values()
                               if isinstance(c, dict) and c.get("credit")]
                    for idx_k, c in saved_choices.items():
                        if isinstance(c, dict) and c.get("vision_score") is not None:
                            preview_scores[f"{int(idx_k):02d}_loop_{s.width}x{s.height}.jpg"] = float(c["vision_score"])
                else:
                    try:
                        got = med_footage.collect_footage(plan, th, work, s, _check_stop, seed=slug, theme_key=theme_key)
                        clips, previews, credits = got.clips, got.previews, got.credits
                        preview_scores = got.scores
                        sources, mode_used = got.sources or ["pexels_video"], "footage"
                        prog.done("motion", f"{len(got.previews)} verified clips"
                                  + (f" ({got.parallax} in 3D)" if getattr(got, "parallax", 0) else "")
                                  + ": " + ", ".join(got.queries[:5]))
                    except med_footage.FootageUnavailable as exc:
                        logger.warning(f"Real footage unavailable ({exc}) — using animated scenes instead")
            if mode_used == "animated":
                prog.start("motion", detail=f"painting {len(plan['scenes'])} animated scenes")
                clips = _render_scenes(plan, work, slug, _check_stop) if not video.exists() else []
                previews = sorted((work / "scenes").glob("*.jpg"))
                sources = ["animated"]
                prog.done("motion", f"{len(plan['scenes'])} scenes ready")
            elif video.exists():
                prog.done("motion", "reused")
            _check_stop()
            stage = "music"
            mb = th.get("music_brief") or {}
            prog.start("music", detail=(f"composing {mb.get('style')} ({', '.join(mb.get('instruments') or [])})"
                                        if mb else ""))
            music = med_music.build_soundtrack(th, duration, work, s, slug)
            th["audio_used"] = med_seo.audio_used(th, {"sfx_stems": music.sfx_stems, "ai_music": music.ai_music,
                                                    "library_tracks": music.library_tracks,
                                                    "music_provider": music.provider})
            _state(slug, "voiced")
            soundtrack_for_short = music.path
            parts = []
            ai = music.ai_music or {}
            if ai.get("generated") or ai.get("reused"):
                parts.append(f"{(ai.get('brief') or {}).get('style', 'AI music')}: {len(ai.get('generated') or [])} new"
                             f" + {len(ai.get('reused') or [])} from library"
                             + (f" (${ai['cost_usd']:.2f})" if ai.get("cost_usd") else ""))
            elif music.library_tracks:
                parts.append(f"{music.provider}: {len(music.library_tracks)} track(s)")
            if ai.get("skipped"):
                parts.append(f"no new music: {ai['skipped']}")
            if music.sfx_stems:
                parts.append("SFX: " + ", ".join(music.sfx_stems))
            if music.ambient:
                parts.append(f"ambient ({th['base_hz']:.0f} Hz, {th['beat_hz']} Hz beat)")
            if music.music_fade_out_minutes:
                parts.append(f"music fades at {music.music_fade_out_minutes}m")
            prog.done("music", " + ".join(parts) if parts else "ambient soundtrack")
            _check_stop()
            stage = "visual"
            prog.start("visual")
            loop = work / f"loop_{mode_used}_{fmt}_{s.width}x{s.height}.mp4"
            if not video.exists() and not loop.exists():
                cyc = med_render.build_scene_loop(clips, loop, work, s, format_style=fmt)
                prog.done("visual", f"{cyc / 60:.1f} min seamless cycle ({fmt})")
            else:
                prog.done("visual", "reused")
            hero_loop_for_short = loop
            _free_intermediates(work)            # the loop exists: its parts and raw downloads aren't needed
            stage = "assemble"
            prog.start("assemble")
            if not video.exists():
                need = disk_needed_for_video(loop, music.path, duration)
                ensure_disk_space(out_dir, need, s)
                med_render.mux_loop(
                    loop, music.path, duration, video, s=s,
                    sleep_dim_minutes=getattr(s, "sleep_dim_minutes", 0),
                    black_screen_after=getattr(s, "black_screen_after", 0),
                )
            prog.done("assemble", f"{minutes:.0f} min video ({fmt})")
        else:
            # photos mode: AI / Pexels / generated stills with a slow zoom
            stage = "motion"
            prog.start("motion", detail="collecting images")
            imgs = med_images.collect_images(th, math.ceil(duration / s.seconds_per_image), work / "images", s, slug)
            previews, credits, sources = imgs.paths, imgs.credits, imgs.sources
            prog.done("motion", f"{len(imgs.paths)} images ({', '.join(sorted(set(imgs.sources)))})")
            stage = "music"
            prog.start("music")
            music = med_music.build_soundtrack(th, duration, work, s, slug)
            th["audio_used"] = med_seo.audio_used(th, {"sfx_stems": music.sfx_stems, "ai_music": music.ai_music,
                                                    "library_tracks": music.library_tracks,
                                                    "music_provider": music.provider})
            _state(slug, "voiced")
            soundtrack_for_short = music.path
            prog.done("music")
            stage = "visual"
            prog.start("visual", detail="rendering slow-zoom segments")
            if not video.exists():
                def _progress(done: int, total: int) -> None:
                    _check_stop(f"after {done}/{total} segments")
                    if done % 5 == 0 or done == total:
                        logger.info(f"Meditation render: {done}/{total} segments")
                segments = med_render.plan_segments(imgs.paths, duration, s.seconds_per_image, s.motion,
                                                    s.fade_seconds)
                med_render.render_video(segments, music.path, video, work, s, progress=_progress)
                shutil.rmtree(work / "segments", ignore_errors=True)
            prog.done("visual")
            prog.start("assemble")
            prog.done("assemble", f"{minutes:.0f} min video")
        _state(slug, "assembled")

        # Optional 9:16 vertical Short auto-repurpose
        short_file = out_dir / "short.mp4"
        if getattr(s, "generate_short", False) and not short_file.exists():
            src_v = hero_loop_for_short if (hero_loop_for_short and hero_loop_for_short.exists()) else video
            src_a = soundtrack_for_short if (soundtrack_for_short and soundtrack_for_short.exists()) else video
            if src_v.exists() and src_a.exists():
                try:
                    med_render.render_short(src_v, src_a, short_file)
                    logger.info(f"Meditation Short ready: {short_file.name}")
                except Exception as exc:
                    logger.debug(f"Meditation Short skipped: {exc}")

        # 7. checks
        stage = "checks"
        prog.start("checks")
        ok, reasons = med_render.check_video(video, duration, s, previews,
                                             strict_length_bounds=(fmt != "quran_recitation"))
        prog.done("checks", "passed" if ok else "; ".join(reasons), status="done" if ok else "warning")

        # 8. SEO (Claude) - describes what is really on screen
        if mode_used == "footage" and fmt != "quran_recitation":
            from meditation import footage as med_footage
            plan["footage_seen"] = med_footage.chosen_descriptions(work)
        plan["visual"] = mode_used
        stage = "seo"
        prog.start("seo", by="claude" if director.claude_status(s)[0] else "local")
        meta = med_seo.build_metadata(
            th, minutes, s, slug, credits,
            music.library_tracks if music else [],
            concept=concept, plan=plan,
            sfx_stems=music.sfx_stems if music else [],
            quran_pkg=quran_pkg,
        )
        atomic_write_json(out_dir / "seo.json", meta)
        _state(slug, "seo_done")
        prog.done("seo", (f"SEO {meta['seo_score']}/100 - " if meta.get("seo_score") is not None else "")
                  + meta["title"], by="claude" if meta.get("written_by") == "claude" else "local")

        # 9. thumbnail
        stage = "thumbnail"
        prog.start("thumbnail")
        thumb_style = s.thumbnail_style if getattr(s, "thumbnail_style", "auto") != "auto" else th.get("thumbnail_style", "classic")
        t_label = quran_pkg.surah_name if quran_pkg else (plan.get("thumbnail_text") or th["label"])
        t_sub = quran_pkg.reciter_name if quran_pkg else (plan.get("thumbnail_sub") or med_seo.length_label(minutes))
        badge_parts = [med_seo.length_label(minutes).upper()]
        if s.resolution == "2160p":
            badge_parts.insert(0, "4K")                  # true: the video is 4K (it is not HDR)
        elif getattr(s, "black_screen_after", 0):
            badge_parts.append("DARK SCREEN")
        elif theme_key == "healing_frequency":
            badge_parts.insert(0, f"{int(round(th['base_hz'] * 2))} Hz")
        variants = med_thumb.make_variants(
            previews or [], t_label, t_sub, out_dir, style=thumb_style, mood=th.get("mood", "day"),
            scores=preview_scores, badge=" • ".join(badge_parts))
        refs = director.trend_thumbnails((concept.get("keywords") or [concept.get("angle") or th["label"]])[0])
        pick, why_pick = med_thumb.choose_variant(variants, meta["title"], th.get("mood", "day"), s=s,
                                                  references=refs, slug=slug)
        thumb = out_dir / "thumbnail.jpg"
        shutil.copyfile(variants[pick]["path"], thumb)
        thumb_style = variants[pick]["style"]
        _state(slug, "thumbnailed")
        prog.done("thumbnail", f"{t_label} ({thumb_style}, design {pick + 1} of {len(variants)})")
        atomic_write_json(out_dir / "manifest.json", {
            "theme": theme_key, "format_style": fmt, "thumbnail_style": thumb_style,
            "playlist": meta.get("playlist") or th.get("playlist"),
            "minutes": minutes, "angle": concept.get("angle"),
            "scenes": plan["scenes"], "image_sources": sources,
            "library_tracks": music.library_tracks if music else [],
            "sfx_stems": music.sfx_stems if music else [],
            "music_provider": music.provider if music else ("quran" if quran_pkg else "ambient"),
            "music_brief": (plan.get("music") or {}).get("brief"),
            "ai_music": music.ai_music if music else {},
            "has_short": short_file.exists(),
            "quran": ({"surah_number": quran_pkg.surah_number, "surah_name": quran_pkg.surah_name,
                       "reciter": quran_pkg.reciter_name, "ayah_count": quran_pkg.ayah_count}
                      if quran_pkg else None),
            "resolution": s.resolution, "width": s.width, "height": s.height,
            "footage_queries": [sc.get("footage_query") for sc in plan["scenes"] if sc.get("footage_query")],
            "vision_scores": preview_scores,
            "thumbnail_variants": [{"file": v["path"].name, "style": v["style"], "cover": v["cover"]}
                                   for v in variants],
            "thumbnail_pick": {"file": variants[pick]["path"].name, "reason": why_pick,
                               "compared_with_trends": len(refs)},
            "planned_by": {"research": c_by, "script": p_by, "seo": meta.get("written_by")},
            "created_at": datetime.now().isoformat(timespec="seconds"),
        })
        recent = (state_store.load("meditation_recent", {}) or {}).get("themes", [])
        state_store.save("meditation_recent", {"themes": (recent + [theme_key])[-10:]})
        quality_report(out_dir, s, plan, meta, {"file": variants[pick]["path"].name, "reason": why_pick})
        # The video, Short and thumbnail are final: the loops, footage and stems behind them are not needed.
        freed = clean_work(out_dir)
        if freed:
            logger.info(f"Freed {freed / 1e9:.1f} GB of working files for {slug}")

        import content_policy
        policy = content_policy.check_text(f"{meta['title']}\n{meta['description']}")
        if not policy.ok:
            ok, reasons = False, reasons + policy.reasons
        untrue = next((c for c in meta.get("seo_checks") or [] if c.get("id") == "truthful" and not c.get("ok")), None)
        if untrue:                                     # never publish a title that promises what isn't there
            ok, reasons = False, reasons + [f"title/description name things the video doesn't have: {untrue['tip']}"]
        if meta.get("seo_score") is not None and meta["seo_score"] < getattr(s, "min_seo_score", 0):
            missing = [c["label"] for c in meta.get("seo_checks") or [] if not c.get("ok")]
            ok, reasons = False, reasons + [f"SEO score {meta['seo_score']}/100 is below the minimum "
                                            f"{s.min_seo_score} (missing: {', '.join(missing)})"]
        if not ok:
            atomic_write_json(out_dir / "held_for_review.json", {"quality_score": None, "reasons": reasons})
            _state(slug, "held")
            prog.start("upload")
            prog.done("upload", "held for review: " + "; ".join(reasons)[:200], status="held")
            prog.finish("held")
            _notify(f"⏸ <b>Meditation video held</b>\n{_esc('; '.join(reasons)[:300])}")
            return Result(slug, out_dir, "held", reasons=reasons)
        _state(slug, "gate_passed")

        if dry_run:
            prog.start("upload")
            prog.done("upload", "dry run: not uploaded", status="skipped")
            prog.finish("gate_passed")
            logger.info(f"Meditation dry run complete: {video}")
            return Result(slug, out_dir, "gate_passed")

        # 10. upload
        stage = "upload"
        prog.start("upload", detail="uploading to the meditation channel")
        from meditation.publish import upload_meditation
        from upload import PublishBlocked
        try:
            video_id = upload_meditation(video, thumb, meta, out_dir, s)
        except PublishBlocked as blocked:
            _state(slug, "held")
            prog.done("upload", str(blocked), status="held")
            prog.finish("held")
            _notify(f"🛑 <b>Meditation upload held</b>\n{_esc(blocked)}")
            return Result(slug, out_dir, "held", reasons=[str(blocked)])
        pa = out_dir / "publish_at.txt"
        _state(slug, "scheduled", video_id=video_id,
               publish_at=pa.read_text(encoding="utf-8").strip() if pa.exists() else None)
        prog.done("upload", f"https://youtu.be/{video_id}")
        prog.finish("scheduled")
        _notify(f"🧘 <b>Meditation video scheduled</b>\n{_esc(meta['title'][:90])}\nhttps://youtu.be/{video_id}")
        return Result(slug, out_dir, "scheduled", video_id=video_id)
    except StopRequested as stop:
        runcontrol.clear_stop(runcontrol.MEDITATION_STOP_FILE)
        logger.warning(f"Meditation: {stop}")
        prog.finish("stopped")
        if slug:
            _state(slug, "failed", error=f"{stage}: {stop}")
        return Result(slug or "", out_dir or s.out_root, "stopped", reasons=[str(stop)])
    except Exception as exc:
        logger.error(f"Meditation pipeline failed at {stage}: {exc}", exc_info=True)
        prog._st(stage).update(status="failed", detail=str(exc)[:300])
        prog.finish("failed")
        if slug:
            _state(slug, "failed", error=f"{stage}: {exc}")
        _notify(f"❌ <b>Meditation pipeline failed</b> at {stage}\n{_esc(str(exc)[:300])}")
        return Result(slug or "", out_dir or s.out_root, "failed", reasons=[f"{stage}: {exc}"])


# Typical size of the finished picture per resolution (Mbit/s, bitrate-capped calm footage) —
# used to warn before work is spent on a video that can't fit on the disk.
# The final check uses the real loop's bitrate.
TYPICAL_MBPS = {"720p": 2.5, "1080p": 6.0, "1440p": 10.0, "2160p": 20.0}


class DiskFull(RuntimeError):
    pass


def free_gb(path: Path) -> float:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free / 1e9


def estimate_video_gb(resolution: str, minutes: float) -> float:
    return TYPICAL_MBPS.get(resolution, 12.0) * minutes * 60 / 8 / 1000 + 0.15


def disk_needed_for_video(loop: Path, soundtrack: Path, duration_s: float) -> float:
    """GB the final video needs: it is the loop repeated (stream copy), so its bitrate is exact."""
    loop_s = max(1.0, float(med_render.probe(loop).get("duration") or 1.0))
    loop_rate = loop.stat().st_size / loop_s
    audio = soundtrack.stat().st_size if soundtrack.exists() else 0
    return (loop_rate * duration_s + audio) / 1e9


def ensure_disk_space(where: Path, need_gb: float, s, margin_gb: float = 1.0) -> None:
    have = free_gb(where)
    if have < need_gb + margin_gb:
        raise DiskFull(
            f"Not enough disk space: this {s.resolution} video needs about {need_gb:.1f} GB but only "
            f"{have:.1f} GB is free on {Path(where).anchor or where}. Choose a lower resolution or a shorter "
            f"length in Meditation Studio, or free some space (old videos in {s.out_root.name}), then press "
            "Generate again to resume.")


# Working files of a finished video that can be large and are never read again: the visual cycle,
# prepared footage loops, rendered scenes, music stems, dim/black intros. Preview images and JSON stay
# (the dashboard gallery and thumbnail regeneration read them).
WORK_MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".ts", ".wav", ".flac", ".mp3", ".m4a", ".aac",
                       ".ogg", ".opus", ".npy", ".raw"}


def clean_work(out_dir: Path) -> int:
    """Delete the media files under *out_dir*/work of a finished video. Returns the bytes freed."""
    work = Path(out_dir) / "work"
    if not work.is_dir():
        return 0
    freed = 0
    for f in work.rglob("*"):
        if f.is_file() and f.suffix.lower() in WORK_MEDIA_SUFFIXES:
            try:
                size = f.stat().st_size
                f.unlink()
                freed += size
            except OSError:
                pass
    for d in sorted((p for p in work.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()                      # only removes folders left empty
        except OSError:
            pass
    return freed


def is_finished(out_dir: Path) -> bool:
    """A run is finished once the final video and its manifest (written last) both exist."""
    return (Path(out_dir) / "video.mp4").exists() and (Path(out_dir) / "manifest.json").exists()


def clean_finished_work(out_root: Path, skip: str | None = None) -> int:
    """Free the work media of every finished video under *out_root* (except *skip*). Returns bytes freed."""
    freed = 0
    root = Path(out_root)
    if not root.is_dir():
        return 0
    for d in root.iterdir():
        if d.is_dir() and d.name != skip and is_finished(d):
            freed += clean_work(d)
    if freed:
        logger.info(f"Freed {freed / 1e9:.1f} GB of working files from finished meditation videos")
    return freed


def _free_intermediates(work: Path) -> None:
    """Delete rebuildable working files that can be many GB (cycle parts, raw downloads)."""
    shutil.rmtree(work / "cycle", ignore_errors=True)
    for raw in (work / "footage").glob("*_raw_*.mp4") if (work / "footage").exists() else []:
        try:
            raw.unlink()
        except OSError:
            pass


def _ram_workers(per_worker_gb: float = 0.8) -> int:
    """How many scene painters fit in free memory (each needs ~0.5 GB + its ffmpeg encoder)."""
    try:
        import psutil
        free_gb = psutil.virtual_memory().available / 1e9
    except Exception:
        return 2
    return max(1, int((free_gb - 0.5) // per_worker_gb))


def _render_scenes(plan: dict, work: Path, slug: str, check_stop) -> list[tuple[Path, float]]:
    """Paint each scene of the script in parallel worker processes. Returns [(clip, seconds_on_screen)]."""
    from concurrent.futures import ProcessPoolExecutor
    from meditation.scenes import render_scene
    scene_dir = work / "scenes"
    scene_dir.mkdir(parents=True, exist_ok=True)
    seed = int.from_bytes(slug.encode()[-8:].ljust(8, b"\0"), "little") % (2 ** 31)
    jobs, out = [], []
    for i, sc in enumerate(plan["scenes"]):
        clip = scene_dir / f"{i:02d}_{sc['scene']}_{sc['variant']}.mp4"
        out.append((clip, float(sc["seconds"])))
        if not clip.exists():
            jobs.append((sc["scene"], sc["variant"], clip, seed + i * 7919, clip.with_suffix(".jpg")))
    if jobs:
        workers = max(1, min(len(jobs), (os.cpu_count() or 2) // 2, _ram_workers()))
        logger.info(f"Painting {len(jobs)} scene(s) with {workers} parallel worker(s)")
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(render_scene, *j) for j in jobs]
            for f in futs:
                f.result()
                check_stop("while painting scenes")
    return out


def run(count: int = 1, theme: str | None = None, minutes: float | None = None,
        dry_run: bool = False, brief: dict | None = None) -> list[Result]:
    """Run *count* videos under the meditation run lock."""
    import runcontrol
    if not runcontrol.acquire_run_lock(runcontrol.MEDITATION_LOCK_FILE):
        logger.warning("Another meditation run is in progress — exiting.")
        return []
    runcontrol.clear_stop(runcontrol.MEDITATION_STOP_FILE)
    try:
        results = []
        for _ in range(max(1, count)):
            r = run_one(theme=theme, minutes=minutes, dry_run=dry_run, brief=brief)
            results.append(r)
            if r.state in ("stopped",):
                break
        return results
    finally:
        runcontrol.release_run_lock(runcontrol.MEDITATION_LOCK_FILE)
