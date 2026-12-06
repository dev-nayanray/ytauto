"""
Multi-account YouTube channels: connect any number, assign them to pipelines.

Registry (data/channels.json):
  channels: { <YouTube channel id>: {title, token, scopes, connected_at} }
  assign:   { "main": <channel id> | None, "meditation": <channel id> | None }

Every connected channel has its own Google login in tokens/<channel id>.json,
keyed by the REAL YouTube channel id, so two channels can never be mixed up.
A pipeline uploads to the channel assigned to its role:
  main        – the tech/AI pipeline. Its code reads token.json, so assigning a
                channel copies that channel's login to token.json.
  meditation  – Meditation Studio. Its settings point token_file at the login.

Each channel also has an identity profile (name, niche, description, audience,
seed topics, keywords, schedule, links, tone, language) used by Channel SEO,
the planners and video descriptions (channel_profiles.json, keyed by channel id).
Anywhere a channel id is accepted, a role name ("main" / "meditation") also
works and means "the channel assigned to that role".
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent
REGISTRY_FILE = BASE / "data" / "channels.json"
TOKENS_DIR = BASE / "tokens"
PROFILES_FILE = BASE / "channel_profiles.json"

ROLES = ("main", "meditation")
ROLE_LABELS = {"main": "Main pipeline", "meditation": "Meditation Studio"}
LABELS = {"main": "Main channel", "meditation": "Meditation channel"}     # kept for messages
CHANNEL_IDS = ROLES                                                       # role names are always valid ids

_lock = threading.RLock()
login_lock = threading.Lock()          # one Google login at a time (they share port 8090)

PROFILE_FIELDS: dict[str, Any] = {
    "name": "", "niche": "", "description": "", "audience": "",
    "seed_topics": [], "keywords": [], "upload_schedule": "", "language": "English",
    "tone": "", "links": [], "notes": "",
}

MEDITATION_DEFAULTS = {
    "niche": "Relaxing music and nature ambience for sleep, meditation, focus and stress relief: "
             "real filmed nature footage (rain, ocean, forests, night skies, fireplaces) with calm ambient music",
    "description": "Long, ad-light relaxing videos to help you fall asleep, meditate, study or unwind — "
                   "real nature scenes with soothing ambient music and soundscapes.",
    "audience": "People who want to sleep better, relax after work, meditate, study or focus",
    "seed_topics": ["sleep music", "rain sounds", "relaxing music", "meditation music", "ocean waves",
                    "nature sounds", "deep sleep", "432 Hz", "fireplace ambience", "study music"],
    "upload_schedule": "new long relaxing videos every day",
    "tone": "calm, warm, gentle; no hype, no health claims",
}


# ── registry ────────────────────────────────────────────────────────────────────

def _read_registry() -> dict:
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("channels", {})
    data.setdefault("assign", {})
    for r in ROLES:
        data["assign"].setdefault(r, None)
    return data


def _write_registry(data: dict) -> None:
    from jsonio import atomic_write_json
    atomic_write_json(REGISTRY_FILE, data)
    try:
        _overview_cache["data"] = None          # channels / roles changed: refresh the overview
    except NameError:
        pass


def _rel(p: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(BASE))
    except ValueError:
        return str(p)


def _abs(p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else BASE / q


def resolve(cid: str | None) -> str | None:
    """A channel id for *cid*: role names map to the channel assigned to that role."""
    cid = str(cid or "").strip()
    if cid in ROLES:
        return _read_registry()["assign"].get(cid)
    return cid or None


def known(cid: str | None) -> bool:
    c = resolve(cid)
    return bool(c) and c in _read_registry()["channels"]


def roles_of(cid: str) -> list[str]:
    assign = _read_registry()["assign"]
    return [r for r in ROLES if assign.get(r) == cid]


def token_path(cid: str) -> Path:
    """The Google login file for a channel (or for the channel assigned to a role)."""
    if cid == "main":
        from config import YOUTUBE_TOKEN_FILE
        return Path(YOUTUBE_TOKEN_FILE)
    if cid == "meditation":
        from meditation import settings as ms
        return ms.load().token_path
    entry = _read_registry()["channels"].get(cid)
    if not entry:
        raise KeyError(cid)
    return _abs(entry["token"])


def verify_login(role: str, yt) -> tuple[bool, str]:
    """Is the Google login behind *yt* the channel assigned to *role*? (1 quota unit.) A role with no
    assigned channel is not judged. Stops a leftover / default login from uploading to the wrong channel."""
    want = _read_registry()["assign"].get(role)
    if not want:
        return True, "no channel assigned to this role"
    try:
        items = yt.channels().list(part="id,snippet", mine=True).execute().get("items") or []
    except Exception as exc:
        return True, f"could not check the channel ({type(exc).__name__}) - not blocking"
    got = items[0]["id"] if items else None
    if got == want:
        return True, "ok"
    name = items[0]["snippet"].get("title") if items else "no channel"
    want_name = (_read_registry()["channels"].get(want) or {}).get("title") or want
    return False, (f"the {ROLE_LABELS.get(role, role)} login is for '{name}', but '{want_name}' is assigned to it. "
                   "Reconnect the channel on the Channels page (or fix token_file in the meditation settings).")


def scopes(cid: str) -> list[str]:
    """The scopes the channel's login was granted (read from the token itself)."""
    import upload
    try:
        data = json.loads(token_path(cid).read_text(encoding="utf-8"))
        sc = data.get("scopes")
        if isinstance(sc, str):
            sc = sc.split()
        if sc:
            return list(sc)
    except (OSError, ValueError, KeyError):
        pass
    return list(upload.SCOPES if cid == "main" else upload.MEDITATION_SCOPES)


def is_connected(cid: str) -> bool:
    try:
        return token_path(cid).exists()
    except Exception:
        return False


def channel_title(cid: str) -> str | None:
    c = resolve(cid)
    entry = _read_registry()["channels"].get(c or "")
    if entry:
        return entry.get("title")
    legacy = BASE / "data" / f"{cid}_channel.json"          # pre-registry meditation/main name files
    if cid in ROLES and legacy.exists():
        try:
            return json.loads(legacy.read_text(encoding="utf-8")).get("title")
        except (OSError, ValueError):
            return None
    return None


def youtube(cid: str):
    """Authenticated YouTube client (refreshes an expired login). Never opens a browser login."""
    if not is_connected(cid):
        raise PermissionError(f"The {LABELS.get(cid, 'channel').lower()} is not connected")
    from upload import get_youtube_service
    return get_youtube_service(token_file=token_path(cid), scopes=scopes(cid))


def full_access(cid: str) -> bool:
    """Uploads + channel management + YouTube Analytics (Drive/Sheets use their own login)."""
    import upload
    return set(upload.YOUTUBE_FULL_SCOPES) <= set(scopes(cid))


def list_channels() -> list[dict]:
    reg = _read_registry()
    out = []
    for cid, e in reg["channels"].items():
        tok = _abs(e["token"])
        out.append({"id": cid, "title": e.get("title") or cid, "connected": tok.exists(),
                    "roles": [r for r in ROLES if reg["assign"].get(r) == cid],
                    "full_access": tok.exists() and full_access(cid),
                    "connected_at": e.get("connected_at"), "label": e.get("title") or cid})
    return out


def register(channel_id: str, title: str, creds_json: str) -> Path:
    """Store a channel's login under tokens/<channel id>.json and add it to the registry."""
    with _lock:
        TOKENS_DIR.mkdir(parents=True, exist_ok=True)
        tok = TOKENS_DIR / f"{channel_id}.json"
        from jsonio import atomic_write_text
        atomic_write_text(tok, creds_json)
        reg = _read_registry()
        reg["channels"][channel_id] = {
            "title": title, "token": _rel(tok),
            "connected_at": datetime.now().isoformat(timespec="seconds"),
        }
        _write_registry(reg)
        # a role already using this channel gets the fresh login too
        for r in roles_of(channel_id):
            assign(r, channel_id)
        return tok


def assign(role: str, cid: str | None) -> None:
    """Make *role* upload to channel *cid* (None = no channel)."""
    if role not in ROLES:
        raise KeyError(role)
    with _lock:
        reg = _read_registry()
        if cid is not None and cid not in reg["channels"]:
            raise KeyError(cid)
        reg["assign"][role] = cid
        _write_registry(reg)
        if role == "main":
            from config import YOUTUBE_TOKEN_FILE
            main_tok = Path(YOUTUBE_TOKEN_FILE)
            if cid:
                shutil.copyfile(_abs(reg["channels"][cid]["token"]), main_tok)
            elif main_tok.exists():
                main_tok.unlink()
        elif role == "meditation":
            from meditation import settings as ms
            ms.save({"token_file": reg["channels"][cid]["token"] if cid else "tokens/_none_meditation.json"})
        _mirror_profile(role, cid)


def disconnect(cid: str) -> None:
    """Forget a channel's login and unassign it everywhere."""
    with _lock:
        reg = _read_registry()
        entry = reg["channels"].get(cid)
        if not entry:
            raise KeyError(cid)
        for r in roles_of(cid):
            assign(r, None)
        reg = _read_registry()
        reg["channels"].pop(cid, None)
        _write_registry(reg)
        try:
            _abs(entry["token"]).unlink(missing_ok=True)
        except OSError:
            pass


def remember_title(cid: str, title: str) -> None:
    c = resolve(cid)
    with _lock:
        reg = _read_registry()
        if c in reg["channels"] and title and reg["channels"][c].get("title") != title:
            reg["channels"][c]["title"] = title
            _write_registry(reg)


def _whoami(token_file: Path, sc: list[str]) -> tuple[str, str]:
    from upload import get_youtube_service
    yt = get_youtube_service(token_file=token_file, scopes=sc)
    items = yt.channels().list(part="snippet", mine=True).execute().get("items") or []
    if not items:
        raise RuntimeError("This Google account has no YouTube channel — create one first, then connect it")
    return items[0]["id"], items[0]["snippet"]["title"]


def connect_new(role: str | None = None, full: bool = False) -> dict:
    """
    Open the Google login, register the channel the user picked and (optionally)
    assign it to *role*. full=True also asks for YouTube Analytics (main pipeline stats).
    Returns {"id", "title", "roles", "full_access", "already": bool}.
    """
    import tempfile
    import upload
    if not login_lock.acquire(blocking=False):
        raise RuntimeError("A Google login is already open — finish it in your browser (or wait up to "
                           "3 minutes for it to expire), then try again.")
    try:
        sc = list(upload.YOUTUBE_FULL_SCOPES if full else upload.MEDITATION_SCOPES)
        creds = upload.run_login(sc)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "token.json"
            tmp.write_text(creds.to_json(), encoding="utf-8")
            channel_id, title = _whoami(tmp, sc)
            creds_json = tmp.read_text(encoding="utf-8")
        already = channel_id in _read_registry()["channels"]
        register(channel_id, title, creds_json)                 # refreshes the login of a known channel
        if role:
            assign(role, channel_id)
        logger.info(f"YouTube channel {'re' if already else ''}connected: {title} ({channel_id})"
                    + (f" → {role}" if role else ""))
        return {"id": channel_id, "title": title, "roles": roles_of(channel_id), "full_access": full,
                "already": already}
    finally:
        login_lock.release()


def connect_workspace() -> str:
    """Separate Google login for Drive backups + Sheets sync. Returns the Google account's email if known."""
    import upload
    if not login_lock.acquire(blocking=False):
        raise RuntimeError("A Google login is already open — finish it in your browser (or wait up to "
                           "3 minutes for it to expire), then try again.")
    try:
        creds = upload.run_login(list(upload.WORKSPACE_SCOPES))
        from jsonio import atomic_write_text
        atomic_write_text(upload.WORKSPACE_TOKEN_FILE, creds.to_json())
        logger.info("Google Drive & Sheets connected")
        return "connected"
    finally:
        login_lock.release()


def workspace_status() -> dict:
    import upload
    tok = upload.workspace_token_file()
    return {"connected": tok is not None, "separate": tok == upload.WORKSPACE_TOKEN_FILE}


def migrate_legacy() -> list[str]:
    """
    One-time: put logins made before the registry (token.json, token_meditation.json)
    into it, keeping their role. Needs one cheap API call per login. Safe to re-run.
    """
    done = []
    reg = _read_registry()
    from config import YOUTUBE_TOKEN_FILE
    from meditation import settings as ms
    s = ms.load()
    candidates = [("main", Path(YOUTUBE_TOKEN_FILE)), ("meditation", s.token_path)]
    for role, tok in candidates:
        if reg["assign"].get(role) or not tok.exists():
            continue
        try:
            sc = scopes("main" if role == "main" else "meditation")
            channel_id, title = _whoami(tok, sc)
            if channel_id not in reg["channels"]:
                register(channel_id, title, tok.read_text(encoding="utf-8"))
            assign(role, channel_id)
            done.append(f"{title} → {role}")
            reg = _read_registry()
        except Exception as exc:
            logger.warning(f"Could not register the existing {role} login: {type(exc).__name__}: {exc}")
    return done


# ── identity profiles ───────────────────────────────────────────────────────────

def _clean(data: dict) -> dict:
    out = {}
    for k, default in PROFILE_FIELDS.items():
        v = data.get(k, default)
        if isinstance(default, list):
            if isinstance(v, str):
                v = [x.strip() for x in v.replace("\n", ",").split(",")]
            v = [str(x).strip()[:120] for x in (v or []) if str(x).strip()][:40]
        else:
            v = str(v or "").strip()[:2000]
        out[k] = v
    return out


def _read_profiles() -> dict:
    try:
        return json.loads(PROFILES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _defaults(key: str, roles: list[str]) -> dict:
    if "meditation" in roles or key == "meditation":
        d = dict(MEDITATION_DEFAULTS)
        try:
            from meditation import settings as ms
            d["name"] = ms.load().channel_name
        except Exception:
            pass
        return _clean(d)
    if "main" in roles or key == "main":
        try:
            import channel_settings
            cs = channel_settings.load()
            return _clean({"niche": cs.get("channel_niche", ""), "description": cs.get("channel_description", ""),
                           "seed_topics": cs.get("seed_topics", [])})
        except Exception:
            pass
    return _clean({})


def _profile_key(cid: str) -> str:
    """Profiles belong to the channel; a role with no channel keeps a role-level profile."""
    return resolve(cid) or cid


def load_profile(cid: str) -> dict:
    """The channel's identity: saved values over sensible defaults."""
    key = _profile_key(cid)
    if key not in ROLES and key not in _read_registry()["channels"]:
        raise KeyError(cid)
    allp = _read_profiles()
    roles = roles_of(key) if key not in ROLES else [key]
    saved = allp.get(key) or {}
    if not saved:                                  # profile written for a role before a channel was assigned
        saved = next((allp[r] for r in roles if allp.get(r)), {})
    prof = {**_defaults(key, roles), **{k: v for k, v in _clean(saved).items() if k in saved}}
    if not prof.get("name"):
        prof["name"] = channel_title(key) or ""
    return prof


def save_profile(cid: str, data: dict) -> dict:
    from jsonio import atomic_write_json
    key = _profile_key(cid)
    merged = _clean({**load_profile(key), **{k: v for k, v in (data or {}).items() if k in PROFILE_FIELDS}})
    allp = _read_profiles()
    allp[key] = merged
    atomic_write_json(PROFILES_FILE, allp)
    for r in (roles_of(key) if key not in ROLES else [key]):
        _mirror_profile(r, key if key not in ROLES else None, merged)
    return merged


def _mirror_profile(role: str, cid: str | None, prof: dict | None = None) -> None:
    """The pipelines read a few identity fields from their own settings files — keep them in sync."""
    try:
        if prof is None:
            if not cid or not _read_profiles().get(cid):
                return
            prof = load_profile(cid)
        if role == "main":
            import channel_settings
            channel_settings.save({"channel_niche": prof["niche"], "channel_description": prof["description"],
                                   "seed_topics": prof["seed_topics"] or channel_settings.get("seed_topics")})
        elif role == "meditation" and prof.get("name"):
            from meditation import settings as ms
            ms.save({"channel_name": prof["name"]})
    except Exception as exc:
        logger.warning(f"profile mirror for {role} failed: {exc}")


def profile_brief(cid: str) -> str:
    """A compact text block describing the channel, for prompts."""
    try:
        p = load_profile(cid)
    except KeyError:
        return ""
    rows = [("Channel name", p["name"]), ("Niche", p["niche"]), ("About", p["description"]),
            ("Audience", p["audience"]), ("Core topics", ", ".join(p["seed_topics"])),
            ("Target keywords", ", ".join(p["keywords"])), ("Upload schedule", p["upload_schedule"]),
            ("Language", p["language"]), ("Tone", p["tone"]), ("Links", ", ".join(p["links"])),
            ("Notes", p["notes"])]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)


# ── live overview of every channel (home page, Telegram /channels) ───────────────

_overview_cache: dict = {"at": 0.0, "data": None}


def _channel_live(cid: str) -> dict:
    """Public stats + the 5 latest uploads of one channel (≈3 YouTube quota units)."""
    yt = youtube(cid)
    item = (yt.channels().list(part="snippet,statistics,contentDetails", id=cid).execute().get("items") or [None])[0]
    if not item:
        item = (yt.channels().list(part="snippet,statistics,contentDetails", mine=True).execute().get("items") or [{}])[0]
    sn, st = item.get("snippet", {}), item.get("statistics", {})
    recent = []
    try:
        uploads = item["contentDetails"]["relatedPlaylists"]["uploads"]
        ids = [x["contentDetails"]["videoId"] for x in yt.playlistItems().list(
            part="contentDetails", playlistId=uploads, maxResults=5).execute().get("items", [])]
        if ids:
            for v in yt.videos().list(part="snippet,statistics,status", id=",".join(ids)).execute().get("items", []):
                recent.append({"id": v["id"], "title": v["snippet"]["title"],
                               "published": v["snippet"].get("publishedAt"),
                               "views": int(v.get("statistics", {}).get("viewCount", 0) or 0),
                               "privacy": v.get("status", {}).get("privacyStatus"),
                               "publish_at": v.get("status", {}).get("publishAt")})
    except Exception as exc:
        logger.info(f"recent uploads for {cid} unavailable: {type(exc).__name__}")
    thumbs = sn.get("thumbnails", {})
    if sn.get("title"):
        remember_title(cid, sn["title"])
    return {"title": sn.get("title"), "handle": sn.get("customUrl"),
            "thumbnail": (thumbs.get("medium") or thumbs.get("default") or {}).get("url"),
            "subscribers": int(st.get("subscriberCount", 0) or 0), "views": int(st.get("viewCount", 0) or 0),
            "videos": int(st.get("videoCount", 0) or 0), "recent": recent}


def _pipeline_counts(role: str) -> dict:
    """Local videos of the pipeline that uploads to this channel."""
    out = {"made": 0, "waiting": 0, "scheduled": 0, "uploaded": 0}
    try:
        if role == "meditation":
            from meditation import settings as ms
            root = ms.load().out_root
            dirs = [d for d in root.iterdir() if d.is_dir() and d.name.startswith("med_")] if root.exists() else []
        else:
            from config import OUTPUT_DIR
            dirs = [d for d in OUTPUT_DIR.iterdir() if d.is_dir()] if OUTPUT_DIR.exists() else []
        for d in dirs:
            if not (d / "video.mp4").exists():
                continue
            out["made"] += 1
            if (d / "uploaded.txt").exists():
                out["uploaded"] += 1
                if (d / "publish_at.txt").exists():
                    try:
                        from datetime import datetime as _dt, timezone as _tz
                        if _dt.fromisoformat((d / "publish_at.txt").read_text().strip()) > _dt.now(_tz.utc):
                            out["scheduled"] += 1
                    except ValueError:
                        pass
            elif not (d / "rejected.json").exists():
                out["waiting"] += 1
    except Exception as exc:
        logger.debug(f"pipeline counts for {role}: {exc}")
    return out


def overview(refresh: bool = False, max_age_s: float = 600) -> dict:
    """Every connected channel with live stats, roles and pipeline status (cached 10 min)."""
    import time
    if not refresh and _overview_cache["data"] and time.time() - _overview_cache["at"] < max_age_s:
        return _overview_cache["data"]
    items = []
    for ch in list_channels():
        row = {**ch, "live": None, "error": None,
               "pipelines": {r: _pipeline_counts(r) for r in ch["roles"]}}
        if ch["connected"]:
            try:
                row["live"] = _channel_live(ch["id"])
            except Exception as exc:
                msg = str(exc)
                row["error"] = ("Login expired — reconnect this channel" if "invalid_grant" in msg
                                else f"{type(exc).__name__}: {msg[:160]}")
        else:
            row["error"] = "Login missing — reconnect this channel"
        items.append(row)
    live = [r["live"] for r in items if r["live"]]
    data = {"channels": items, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "totals": {"channels": len(items), "subscribers": sum(x["subscribers"] for x in live),
                       "views": sum(x["views"] for x in live), "videos": sum(x["videos"] for x in live)}}
    _overview_cache.update(at=time.time(), data=data)
    return data
