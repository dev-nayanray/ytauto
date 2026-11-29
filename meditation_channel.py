"""
Automation for the separate meditation YouTube channel.

One run = one new, unique long-form meditation video, rendered and scheduled
on the meditation channel. Nothing here touches the main (AI) channel: it has
its own OAuth token, output folder, publish calendar, playlists and state.

    python meditation_channel.py --auth        # once: sign in, pick the MEDITATION channel
    python meditation_channel.py               # render + upload the next video
    python meditation_channel.py --dry-run     # render only
    python meditation_channel.py --status      # what's been published / scheduled

Run it daily from Windows Task Scheduler (run_meditation.bat, see README).

Each run:
  1. posts the viewer comment on videos that have gone live since last run
  2. finishes a video left half-done by a crashed run (render or upload) if any
  3. otherwise picks the next theme / length from the rotation and renders a
     new video with a fresh seed: new scene terrain, star fields, music voicing,
     scene order and a title not used before
  4. uploads it, scheduled for the next free publish day at MEDITATION_PUBLISH_HOUR_UTC
  5. deletes the heavy intermediates, and video files older than MEDITATION_KEEP_VIDEO_DAYS

Settings (.env, all optional):
  MEDITATION_CLIENT_SECRETS_FILE  OAuth client JSON (default: same as main channel)
  MEDITATION_TOKEN_FILE           default token_meditation.json
  MEDITATION_PRIVACY              scheduled (default) | public | unlisted | private
  MEDITATION_PUBLISH_HOUR_UTC     default 14 (= 8 PM Bangladesh, 9 AM US East)
  MEDITATION_VIDEOS_PER_DAY       default 1
  MEDITATION_THEMES               comma list, default all themes, in rotation
  MEDITATION_MINUTES              comma list rotated per video, default 90
  MEDITATION_KEEP_VIDEO_DAYS      default 3
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import BASE_DIR, YOUTUBE_CLIENT_SECRETS
from jsonio import atomic_write_text
from meditation_video import MEDITATION_OUTPUT, THEMES, produce

logger = logging.getLogger("meditation_channel")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",   # needed to post comments
]

_secrets_env = os.environ.get("MEDITATION_CLIENT_SECRETS_FILE", "").strip()
CLIENT_SECRETS = BASE_DIR / _secrets_env if _secrets_env else YOUTUBE_CLIENT_SECRETS
TOKEN_FILE = BASE_DIR / os.environ.get("MEDITATION_TOKEN_FILE", "token_meditation.json")
PRIVACY = os.environ.get("MEDITATION_PRIVACY", "scheduled").strip().lower()
STATE_FILE = MEDITATION_OUTPUT / "state.json"
LOCK_FILE = MEDITATION_OUTPUT / ".run.lock"
_HEAVY = ["scenes", "segments", "music_work", "clips", "loop.mp4", "music.m4a"]


def _int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return v if lo <= v <= hi else default


def _list(name: str, default: list[str]) -> list[str]:
    raw = os.environ.get(name, "").strip()
    return [x.strip() for x in raw.split(",") if x.strip()] if raw else default


PUBLISH_HOUR = _int("MEDITATION_PUBLISH_HOUR_UTC", 14, 0, 23)
PER_DAY = _int("MEDITATION_VIDEOS_PER_DAY", 1, 1, 5)
KEEP_DAYS = _int("MEDITATION_KEEP_VIDEO_DAYS", 3, 0, 365)


def theme_rotation() -> list[str]:
    themes = [t for t in _list("MEDITATION_THEMES", list(THEMES)) if t in THEMES]
    return themes or list(THEMES)


def minutes_rotation() -> list[int]:
    out = []
    for m in _list("MEDITATION_MINUTES", ["90"]):
        try:
            if 10 <= int(m) <= 600:
                out.append(int(m))
        except ValueError:
            pass
    return out or [90]


# ── state ──────────────────────────────────────────────────────────────────────

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("state.json unreadable — starting a fresh state (videos stay on disk)")
    return {"run": 0, "channel": None, "videos": [], "playlists": {}}


def save_state(state: dict) -> None:
    MEDITATION_OUTPUT.mkdir(parents=True, exist_ok=True)
    atomic_write_text(STATE_FILE, json.dumps(state, indent=2, ensure_ascii=False))


def _acquire_lock() -> bool:
    MEDITATION_OUTPUT.mkdir(parents=True, exist_ok=True)
    if LOCK_FILE.exists() and time.time() - LOCK_FILE.stat().st_mtime < 6 * 3600:
        return False                      # a run is (very likely) still going
    LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


# ── YouTube ────────────────────────────────────────────────────────────────────

def youtube_service(interactive: bool = False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES) if TOKEN_FILE.exists() else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        elif interactive:
            from google_auth_oauthlib.flow import InstalledAppFlow
            if not CLIENT_SECRETS.exists():
                raise SystemExit(f"OAuth client file not found: {CLIENT_SECRETS}")
            print("\nA browser window will open. Sign in and CHOOSE THE MEDITATION CHANNEL "
                  "(not your AI channel) when Google asks which account/channel to use.\n")
            creds = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS), SCOPES) \
                .run_local_server(port=0, prompt="select_account consent")
        else:
            raise SystemExit("Meditation channel not connected — run: python meditation_channel.py --auth")
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def _my_channel(yt) -> dict:
    items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    if not items:
        raise SystemExit("This Google account has no YouTube channel.")
    return {"id": items[0]["id"], "title": items[0]["snippet"]["title"]}


def _main_channel_id() -> str | None:
    """Channel id behind the main pipeline's token.json, without ever opening a browser."""
    main_token = BASE_DIR / "token.json"
    if not main_token.exists():
        return None
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        creds = Credentials.from_authorized_user_file(str(main_token))
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
        return _my_channel(build("youtube", "v3", credentials=creds))["id"]
    except Exception:
        return None


def authenticate() -> None:
    if TOKEN_FILE.exists():
        TOKEN_FILE.unlink()               # force the account/channel picker
    yt = youtube_service(interactive=True)
    ch = _my_channel(yt)
    state = load_state()
    if ch["id"] == _main_channel_id():
        TOKEN_FILE.unlink(missing_ok=True)
        raise SystemExit(f"'{ch['title']}' is your MAIN (AI) channel. Run --auth again and pick the "
                         "meditation channel (switch account / brand channel in the Google prompt).")
    state["channel"] = ch
    save_state(state)
    print(f"Connected meditation channel: {ch['title']}  ({ch['id']})")


def _verified_service(state: dict):
    """Service for the meditation channel; refuses if the token now points elsewhere."""
    yt = youtube_service()
    ch = _my_channel(yt)
    expected = (state.get("channel") or {}).get("id")
    if not expected:
        raise SystemExit("Run `python meditation_channel.py --auth` first.")
    if ch["id"] != expected or ch["id"] == _main_channel_id():
        raise SystemExit(f"Token is for '{ch['title']}', not the meditation channel — re-run --auth.")
    return yt


def next_slot(state: dict, now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    taken: dict = {}
    for v in state["videos"]:
        if v.get("publish_at"):
            d = datetime.fromisoformat(v["publish_at"]).date()
            taken[d] = taken.get(d, 0) + 1
    slot = now.replace(hour=PUBLISH_HOUR, minute=0, second=0, microsecond=0)
    if slot < now + timedelta(hours=1):
        slot += timedelta(days=1)
    while taken.get(slot.date(), 0) >= PER_DAY:
        slot += timedelta(days=1)
    return slot


def upload(state: dict, entry: dict) -> None:
    from googleapiclient.http import MediaFileUpload
    from upload import _execute_resumable, sanitize_metadata

    folder = MEDITATION_OUTPUT / entry["folder"]
    seo = json.loads((folder / "seo.json").read_text(encoding="utf-8"))
    yt = _verified_service(state)
    publish_at = next_slot(state)
    title, desc, tags = sanitize_metadata(seo["title"], " ".join(seo["hashtags"]) + "\n\n" + seo["description"],
                                          seo["tags"])
    status = {"selfDeclaredMadeForKids": False}
    if PRIVACY == "scheduled":
        status |= {"privacyStatus": "private", "publishAt": publish_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")}
    else:
        status["privacyStatus"] = PRIVACY if PRIVACY in {"public", "unlisted", "private"} else "private"
        publish_at = datetime.now(timezone.utc)
    body = {"snippet": {"title": title, "description": desc, "tags": tags,
                        "categoryId": seo.get("category_id", "10"), "defaultLanguage": "en"},
            "status": status}
    logger.info(f"Uploading to {state['channel']['title']}: '{title}' "
                f"({'publishes ' + publish_at.strftime('%Y-%m-%d %H:%M UTC') if PRIVACY == 'scheduled' else PRIVACY})")
    media = MediaFileUpload(str(folder / "video.mp4"), mimetype="video/mp4", resumable=True,
                            chunksize=16 * 1024 * 1024)
    video_id = _execute_resumable(yt.videos().insert(part="snippet,status", body=body, media_body=media))
    entry.update(video_id=video_id, publish_at=publish_at.isoformat(), title=title,
                 uploaded_at=datetime.now(timezone.utc).isoformat())
    save_state(state)                      # recorded before optional steps: never double-upload
    logger.info(f"Uploaded: https://youtu.be/{video_id}")

    try:
        yt.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(
            str(folder / "thumbnail.jpg"), mimetype="image/jpeg")).execute()
    except Exception as exc:
        logger.warning(f"Thumbnail not set ({exc}). Custom thumbnails need a phone-verified channel.")
    try:
        name = seo.get("playlist") or "Meditation Music"
        pid = state["playlists"].get(name)
        if not pid:
            pid = yt.playlists().insert(part="snippet,status", body={
                "snippet": {"title": name, "description": f"{name}. Long, calm, no talking."},
                "status": {"privacyStatus": "public"}}).execute()["id"]
            state["playlists"][name] = pid
            save_state(state)
        yt.playlistItems().insert(part="snippet", body={"snippet": {
            "playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()
    except Exception as exc:
        logger.warning(f"Playlist step skipped: {exc}")


def post_live_comments(state: dict) -> None:
    """Comments are rejected on private videos, so post them once a video is live."""
    now = datetime.now(timezone.utc)
    due = [v for v in state["videos"] if v.get("video_id") and not v.get("commented")
           and v.get("comment_tries", 0) < 3 and datetime.fromisoformat(v["publish_at"]) <= now]
    if not due:
        return
    try:
        yt = _verified_service(state)
    except SystemExit as exc:
        logger.warning(f"Comments skipped: {exc}")
        return
    for v in due:
        folder = MEDITATION_OUTPUT / v["folder"]
        try:
            text = json.loads((folder / "seo.json").read_text(encoding="utf-8")).get("engagement_comment")
        except Exception:
            text = None
        text = text or "🌙 What brought you here today? I hope this gives you a calm moment."
        try:
            yt.commentThreads().insert(part="snippet", body={"snippet": {
                "videoId": v["video_id"], "topLevelComment": {"snippet": {"textOriginal": text}}}}).execute()
            v["commented"] = True
            logger.info(f"Posted comment on {v['video_id']} (pin it in YouTube Studio)")
        except Exception as exc:
            v["comment_tries"] = v.get("comment_tries", 0) + 1
            logger.warning(f"Comment on {v['video_id']} failed: {exc}")
    save_state(state)


# ── housekeeping ───────────────────────────────────────────────────────────────

def cleanup(state: dict) -> None:
    now = datetime.now(timezone.utc)
    for v in state["videos"]:
        if not v.get("video_id"):
            continue
        folder = MEDITATION_OUTPUT / v["folder"]
        for name in _HEAVY:
            p = folder / name
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.exists():
                p.unlink()
        mp4 = folder / "video.mp4"
        if mp4.exists() and KEEP_DAYS and now - datetime.fromisoformat(v["uploaded_at"]) > timedelta(days=KEEP_DAYS):
            mp4.unlink()
            logger.info(f"Deleted uploaded video file {v['folder']}/video.mp4 (kept {KEEP_DAYS} days)")


def _notify(text: str) -> None:
    try:
        import telegram_bot
        telegram_bot.send(f"🧘 <b>Meditation channel</b>\n{telegram_bot.esc(text)}")
    except Exception:
        pass


# ── run ────────────────────────────────────────────────────────────────────────

def run(dry_run: bool, theme: str | None = None, minutes: int | None = None) -> int:
    state = load_state()
    if not dry_run and not (state.get("channel") and TOKEN_FILE.exists()):
        logger.critical("Meditation channel not connected — run: python meditation_channel.py --auth")
        return 2
    if not dry_run:
        post_live_comments(state)

    # Resume a video a previous run rendered but never uploaded.
    entry = next((v for v in state["videos"] if not v.get("video_id") and not v.get("dry_run")), None)
    if entry is None or dry_run:
        themes, mins = theme_rotation(), minutes_rotation()
        n = state["run"]
        theme = theme or themes[n % len(themes)]
        minutes = minutes or mins[n % len(mins)]
        day = datetime.now().strftime("%Y-%m-%d")
        folder, k = f"{day}_{theme}_{minutes}m", 2
        while (MEDITATION_OUTPUT / folder).exists():
            folder, k = f"{day}_{theme}_{minutes}m_{k}", k + 1
        entry = {"folder": folder, "theme": theme, "minutes": minutes,
                 "seed": random.randrange(1_000_000_000), "dry_run": dry_run}
        state["videos"].append(entry)
        if not dry_run:
            state["run"] = n + 1
        save_state(state)
    else:
        logger.info(f"Resuming unfinished video {entry['folder']}")

    used = {v["title"] for v in state["videos"] if v.get("title")}
    out = produce(entry["theme"], entry["minutes"], seed=entry["seed"],
                  out_dir=MEDITATION_OUTPUT / entry["folder"], avoid_titles=used)
    entry["title"] = json.loads((out / "seo.json").read_text(encoding="utf-8"))["title"]
    save_state(state)

    if dry_run:
        logger.info(f"Dry run: rendered {out / 'video.mp4'} (not uploaded)")
        return 0
    try:
        upload(state, entry)
    except SystemExit:
        raise
    except Exception as exc:
        logger.error(f"Upload failed, will retry next run: {exc}", exc_info=True)
        _notify(f"Upload failed for {entry['folder']}: {exc}")
        return 1
    save_state(state)
    _notify(f"Scheduled: {entry['title']}\nhttps://youtu.be/{entry['video_id']}\n"
            f"Publishes {entry['publish_at'][:16].replace('T', ' ')} UTC")
    cleanup(state)
    return 0


def status() -> None:
    state = load_state()
    ch = state.get("channel")
    print(f"Channel: {ch['title'] if ch else 'NOT CONNECTED (run --auth)'}")
    print(f"Rotation: themes={theme_rotation()} minutes={minutes_rotation()} "
          f"publish {PUBLISH_HOUR:02d}:00 UTC, {PER_DAY}/day, privacy={PRIVACY}")
    print(f"Next publish slot: {next_slot(state).strftime('%Y-%m-%d %H:%M UTC')}")
    for v in state["videos"][-15:]:
        tag = "dry-run" if v.get("dry_run") else ("uploaded" if v.get("video_id") else "pending")
        print(f"  [{tag:8s}] {v['folder']:38s} {v.get('publish_at', '')[:16]}  {v.get('title', '')}")


def main() -> None:
    from config import setup_logging
    setup_logging()
    p = argparse.ArgumentParser(description="Automated meditation channel")
    p.add_argument("--auth", action="store_true", help="connect the meditation YouTube channel")
    p.add_argument("--status", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="render the next video but don't upload")
    p.add_argument("--theme", choices=list(THEMES), help="override the rotation for this run")
    p.add_argument("--minutes", type=int, help="override the length for this run")
    a = p.parse_args()
    if a.auth:
        return authenticate()
    if a.status:
        return status()
    if not _acquire_lock():
        logger.warning("Another meditation run is in progress — exiting.")
        sys.exit(0)
    try:
        code = run(a.dry_run, a.theme, a.minutes)
    except Exception as exc:
        logger.critical(f"Meditation run failed: {exc}", exc_info=True)
        _notify(f"Run failed: {exc}")
        code = 1
    finally:
        LOCK_FILE.unlink(missing_ok=True)
    sys.exit(code)


if __name__ == "__main__":
    main()
