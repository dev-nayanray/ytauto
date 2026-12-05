"""
Tutorial Studio pipeline: one call makes (and uploads) one coding tutorial.

  plan (Claude) → voice + slides + render → quality check → thumbnail → SEO → upload

Uploads go to the channel assigned to the MAIN pipeline (Account page). Every
stage reuses its outputs, so a stopped or failed run resumes where it ended.
Live status is written to <out_root>/_current_run.json for the dashboard.
"""
from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tutorial import render as trender
from tutorial import settings as tset
from tutorial import slides

logger = logging.getLogger("tutorial")

STAGES = [("plan", "Lesson plan"), ("render", "Voice, slides & video"), ("checks", "Quality check"),
          ("thumbnail", "Thumbnail"), ("seo", "SEO"), ("upload", "Upload")]


class StopRequested(Exception):
    pass


@dataclass
class Result:
    slug: str
    out_dir: Path
    state: str
    video_id: str | None = None
    reasons: list[str] = field(default_factory=list)


class Progress:
    def __init__(self, root: Path):
        self.root, self.out_dir = root, None
        self.data = {"slug": None, "started": datetime.now().isoformat(timespec="seconds"), "finished": None,
                     "state": "running", "current": None,
                     "stages": [{"key": k, "label": lb, "status": "pending", "detail": ""} for k, lb in STAGES]}

    def _st(self, key):
        return next(x for x in self.data["stages"] if x["key"] == key)

    def attach(self, slug: str, out_dir: Path) -> None:
        self.data["slug"], self.out_dir = slug, out_dir
        self._write()

    def start(self, key: str, detail: str = "") -> None:
        self._st(key).update(status="running", detail=detail)
        self.data["current"] = key
        logger.info(f"> {self._st(key)['label']}{' - ' + detail if detail else ''}")
        self._write()

    def done(self, key: str, detail: str = "", status: str = "done") -> None:
        self._st(key).update(status=status, detail=detail or self._st(key)["detail"])
        logger.info(f"OK {self._st(key)['label']}{' - ' + detail if detail else ''}")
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


def make_slug(topic: str, root: Path) -> str:
    base = "tut_" + datetime.now().strftime("%Y%m%d") + "_" + (re.sub(r"[^a-z0-9]+", "_", topic.lower()).strip("_")[:40]
                                                           or "lesson")
    slug, n = base, 2
    while (root / slug).exists():
        slug, n = f"{base}_{n}", n + 1
    return slug


def recent_titles(root: Path, limit: int = 25) -> list[str]:
    from jsonio import read_json
    if not root.exists():
        return []
    dirs = sorted((d for d in root.iterdir() if d.is_dir() and d.name.startswith("tut_")), key=lambda d: d.stat().st_mtime)
    return [((read_json(d / "lesson.json", default={}) or {}).get("title") or d.name) for d in dirs[-limit:]]


def build_seo(lesson: dict, chapters: list[tuple[float, str]], s) -> dict:
    seo = dict(lesson.get("seo") or {})
    lines = [seo.get("description") or lesson.get("summary") or ""]
    if chapters:
        lines += ["", "Chapters:" if lesson.get("language") != "bn" else "অধ্যায়:"]
        for t, h in chapters:
            m, sec = divmod(int(t), 60)
            lines.append(f"{m}:{sec:02d} {h}")
    try:
        import channels
        prof = channels.load_profile("main")
        if prof.get("links"):
            lines += [""] + [f"• {ln}" for ln in prof["links"][:6]]
    except Exception:
        prof = {}
    tags = [t for t in (seo.get("tags") or []) if t][:18]
    hashtags = ["#" + re.sub(r"[^A-Za-z0-9]", "", t.title()) for t in tags[:3] if re.sub(r"[^A-Za-z0-9]", "", t)]
    if hashtags:
        lines += ["", " ".join(hashtags)]
    return {"title": (seo.get("title") or lesson["title"])[:95], "description": "\n".join(lines).strip(),
            "tags": tags, "language": lesson.get("language", "en")}


def check_video(path: Path, expected_s: float) -> list[str]:
    from meditation.render import mean_volume_db, probe
    info = probe(path)
    reasons = []
    if info["duration"] < 30:
        reasons.append(f"video is only {info['duration']:.0f}s long")
    if abs(info["duration"] - expected_s) > max(5, expected_s * 0.05):
        reasons.append(f"duration {info['duration']:.0f}s differs from the narration ({expected_s:.0f}s)")
    if not info["has_audio"]:
        reasons.append("no audio track")
    elif mean_volume_db(path, min(20.0, info["duration"] / 3), 15) < -45:
        reasons.append("narration is near-silent")
    return reasons


def upload(video: Path, thumb: Path, seo: dict, out_dir: Path, s, approved: bool = False) -> str:
    """Upload to the channel assigned to the main pipeline (category Education)."""
    import channels
    import upload as up
    sentinel = out_dir / "uploaded.txt"
    if sentinel.exists():
        return sentinel.read_text(encoding="utf-8").strip()
    ok, reason = up.publish_guard(out_dir, approved=approved)
    if not ok:
        raise up.PublishBlocked(reason)
    if not channels.is_connected("main"):
        raise up.PublishBlocked("no channel is assigned to the main pipeline — Account page → YouTube channels")
    pa_file = out_dir / "publish_at.txt"
    with up._slot_lock:
        slot = up.next_publish_slot(datetime.now(timezone.utc) + timedelta(hours=1), root=s.out_root,
                                    cap=s.uploads_per_day, privacy=s.privacy)
        if slot is None:
            raise up.PublishBlocked(f"daily cap reached ({s.uploads_per_day}/day)")
        pa_file.write_text(slot.isoformat(), encoding="utf-8")
    try:
        yt = channels.youtube("main")
        title, description, tags = up.sanitize_metadata(seo["title"], seo["description"], seo.get("tags", []))
        lang = "bn" if seo.get("language") == "bn" else "en"
        body = {"snippet": {"title": title, "description": description, "tags": tags, "categoryId": s.category_id,
                            "defaultLanguage": lang, "defaultAudioLanguage": lang},
                "status": up._build_status(slot, privacy=s.privacy)}
        from googleapiclient.http import MediaFileUpload
        media = MediaFileUpload(str(video), mimetype="video/mp4", resumable=True, chunksize=16 * 1024 * 1024)
        video_id = up._execute_resumable(yt.videos().insert(part="snippet,status", body=body, media_body=media))
    except BaseException:
        pa_file.unlink(missing_ok=True)
        raise
    sentinel.write_text(video_id, encoding="utf-8")
    try:
        up._set_thumbnail(yt, video_id, thumb)
    except Exception as exc:
        logger.warning(f"thumbnail upload failed (non-fatal): {exc}")
    return video_id


def run_one(topic: str | None = None, language: str | None = None, minutes: float | None = None,
            dry_run: bool = False, s=None, slug: str | None = None) -> Result:
    import runcontrol
    from jsonio import atomic_write_json, read_json
    from tutorial import planner
    s = s or tset.load()
    problems = s.validate()
    if problems:
        raise ValueError("tutorial settings: " + "; ".join(problems))
    lang = language or s.language
    minutes = s.clamp_minutes(minutes)
    prog = Progress(s.out_root)
    stage = "plan"

    def _check_stop(what: str = "") -> None:
        if runcontrol.stop_requested(runcontrol.TUTORIAL_STOP_FILE):
            raise StopRequested(f"stopped during {stage} {what}".strip())

    out_dir = None
    try:
        if slug is None:                                # resume an unfinished lesson
            cur = read_json(s.out_root / "_current_run.json", default=None) or {}
            prev = s.out_root / str(cur.get("slug") or "")
            if cur.get("state") in ("failed", "stopped") and cur.get("slug") and (prev / "lesson.json").exists() \
                    and not (prev / "uploaded.txt").exists() and not topic:
                slug = cur["slug"]
                logger.info(f"Resuming the unfinished tutorial {slug}")
        saved = read_json(s.out_root / slug / "lesson.json", default=None) if slug else None
        prog.start("plan", "Claude is writing the lesson" if not saved else "reused")
        if saved:
            lesson, by = saved, saved.get("planned_by", "claude")
        else:
            lesson, by = planner.write_lesson(topic, lang, minutes, s, recent_titles(s.out_root), slug or "tutorial")
            lesson["planned_by"] = by
        slug = slug or make_slug(lesson.get("topic") or lesson["title"], s.out_root)
        out_dir = s.out_root / slug
        work = out_dir / "work"
        work.mkdir(parents=True, exist_ok=True)
        prog.attach(slug, out_dir)
        atomic_write_json(out_dir / "lesson.json", lesson)
        prog.done("plan", f"{lesson['title']} · {len(lesson['segments'])} segments · "
                          f"{'Bangla' if lesson['language'] == 'bn' else 'English'} · by {by}")
        _check_stop()

        stage = "render"
        roleplay = (lesson.get("video_style") or s.video_style) == "roleplay"
        prog.start("render", f"{len(lesson['segments'])} segments · "
                             f"{'Mentor + Learner dialogue' if roleplay else 'one narrator'}")
        video = out_dir / "video.mp4"

        def _progress(done: int, total: int) -> None:
            prog._st("render")["detail"] = f"segment {done}/{total}"
            prog._write()
        info = trender.render_lesson(lesson, work, video, s, progress=_progress, check_stop=_check_stop)
        if info.get("video_style") == "roleplay":
            prog.done("render", f"{info['duration'] / 60:.1f} min · {s.mentor_name} & {s.learner_name} · "
                                f"{info.get('turns', 0)} dialogue turns · {len(info['captions'])} subtitle lines")
        else:
            prog.done("render", f"{info['duration'] / 60:.1f} min, {len(info['photos'])} real photos, "
                                f"{len(info['captions'])} subtitle lines")

        stage = "checks"
        prog.start("checks")
        narr = sum(trender.tts.probe_duration(work / f"seg_{i:02d}" / "audio.m4a") for i in range(len(lesson["segments"])))
        reasons = check_video(video, narr)
        prog.done("checks", "passed" if not reasons else "; ".join(reasons), "done" if not reasons else "warning")

        stage = "thumbnail"
        prog.start("thumbnail")
        theme = slides.Theme(s.width, s.height, lesson["language"], s.accent_color, s.brand_name)
        if info.get("video_style") == "roleplay":
            from tutorial import characters
            portraits = trender.character_portraits(s)
            thumb = characters.render_roleplay_thumbnail(
                lesson, theme, out_dir / "thumbnail.jpg", s.mentor_name, s.learner_name,
                portraits.get("mentor"), portraits.get("learner"))
            prog.done("thumbnail", f"{s.mentor_name} & {s.learner_name} · {lesson.get('thumbnail_text', '')}")
        else:
            photo = next(iter(info["photos"].values()), None)
            thumb = slides.render_thumbnail(lesson, theme, photo, out_dir / "thumbnail.jpg")
            prog.done("thumbnail", lesson.get("thumbnail_text", ""))

        stage = "seo"
        prog.start("seo")
        seo = build_seo(lesson, trender.chapters(lesson, work), s)
        import content_policy
        pol = content_policy.check_text(f"{seo['title']}\n{seo['description']}")
        if not pol.ok:
            reasons += pol.reasons
        atomic_write_json(out_dir / "seo.json", seo)
        prog.done("seo", seo["title"])
        atomic_write_json(out_dir / "manifest.json", {
            "title": lesson["title"], "topic": lesson.get("topic"), "language": lesson["language"],
            "level": lesson.get("level"), "minutes": round(info["duration"] / 60, 1), "resolution": s.resolution,
            "segments": len(lesson["segments"]), "planned_by": by,
            "video_style": info.get("video_style", "slides"),
            "characters": ({"mentor": s.mentor_name, "learner": s.learner_name,
                            "style": s.character_style, "voices": [v for v in s.voices(lesson["language"]).values()],
                            "turns": info.get("turns", 0)} if info.get("video_style") == "roleplay" else {}),
            "created_at": datetime.now().isoformat(timespec="seconds")})

        if reasons or s.review_before_upload:
            atomic_write_json(out_dir / "held_for_review.json",
                              {"reasons": reasons or ["review before upload is on (Tutorial settings)"]})
            prog.start("upload")
            prog.done("upload", "waiting for your approval: " + "; ".join(reasons or ["review is on"]), "held")
            prog.finish("held")
            return Result(slug, out_dir, "held", reasons=reasons)
        if dry_run:
            prog.start("upload")
            prog.done("upload", "dry run: not uploaded", "skipped")
            prog.finish("ready")
            return Result(slug, out_dir, "ready")

        stage = "upload"
        prog.start("upload", "uploading to the main channel")
        import upload as up
        try:
            vid = upload(video, thumb, seo, out_dir, s)
        except up.PublishBlocked as blocked:
            prog.done("upload", str(blocked), "held")
            prog.finish("held")
            return Result(slug, out_dir, "held", reasons=[str(blocked)])
        prog.done("upload", f"https://youtu.be/{vid}")
        prog.finish("scheduled")
        _notify(f"🎓 <b>Tutorial uploaded</b>\n{seo['title'][:90]}\nhttps://youtu.be/{vid}")
        return Result(slug, out_dir, "scheduled", video_id=vid)
    except StopRequested as stop:
        runcontrol.clear_stop(runcontrol.TUTORIAL_STOP_FILE)
        prog.finish("stopped")
        return Result(slug or "", out_dir or s.out_root, "stopped", reasons=[str(stop)])
    except Exception as exc:
        logger.error(f"Tutorial pipeline failed at {stage}: {exc}", exc_info=True)
        prog._st(stage).update(status="failed", detail=str(exc)[:300])
        prog.finish("failed")
        _notify(f"❌ <b>Tutorial failed</b> at {stage}\n{str(exc)[:300]}")
        return Result(slug or "", out_dir or s.out_root, "failed", reasons=[f"{stage}: {exc}"])


def _notify(text: str) -> None:
    try:
        import telegram_bot
        telegram_bot.send(text)
    except Exception:
        pass


def run(topic: str | None = None, language: str | None = None, minutes: float | None = None,
        dry_run: bool = False) -> Result | None:
    import runcontrol
    if not runcontrol.acquire_run_lock(runcontrol.TUTORIAL_LOCK_FILE):
        logger.warning("Another tutorial run is in progress — exiting.")
        return None
    runcontrol.clear_stop(runcontrol.TUTORIAL_STOP_FILE)
    try:
        return run_one(topic=topic, language=language, minutes=minutes, dry_run=dry_run)
    finally:
        runcontrol.release_run_lock(runcontrol.TUTORIAL_LOCK_FILE)
