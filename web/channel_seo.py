"""Channel-level SEO: fetch, analyze, generate, apply, score.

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
from web.core import logger, BASE

router = APIRouter()


_CHANNEL_SEO_FILE = BASE / "channel_seo.json"


def _cid(value: Any) -> str:
    """
    Which channel a request is about: a connected channel's YouTube id, or a role
    ("main" / "meditation" = the channel assigned to it). Default: main.
    """
    import channels
    cid = str(value or "main").strip()
    if cid.lower() in channels.ROLES:
        return cid.lower()
    if channels.known(cid):
        return cid
    raise ValueError(f"unknown channel {cid!r} — connect it on the Account page first")


def _seo_key(cid: str) -> str:
    import channels
    real = channels.resolve(cid) or cid
    return "channel_seo" if real == "main" else f"channel_seo_{real}"


def _channel_seo_load(cid: str = "main") -> dict:
    import state_store
    key = _seo_key(cid)
    return state_store.load(key, {}, legacy=_CHANNEL_SEO_FILE) if key == "channel_seo" else state_store.load(key, {})


def _channel_seo_save(data: dict, cid: str = "main") -> None:
    import state_store
    state_store.save(_seo_key(cid), data)


def _not_connected(cid: str) -> JSONResponse:
    import channels
    if cid in channels.ROLES:
        msg = (f"No channel is assigned to the {channels.ROLE_LABELS[cid]} yet — connect one on the Account page "
               "and set it as the channel for this pipeline.")
    else:
        msg = "This channel's login is missing or was removed — reconnect it on the Account page."
    return JSONResponse({"connected": False, "needs_connect": True, "error": msg}, status_code=400)


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


# ── channels & identities ───────────────────────────────────────────────────────

@router.get("/api/channels")
async def list_channels() -> JSONResponse:
    import channels
    reg = await asyncio.to_thread(channels._read_registry)
    return JSONResponse({"channels": await asyncio.to_thread(channels.list_channels),
                         "assign": reg["assign"], "roles": channels.ROLE_LABELS})


@router.get("/api/channels/overview")
async def channels_overview(refresh: bool = False) -> JSONResponse:
    """All connected channels with live stats, latest uploads and pipeline status (cached 10 min)."""
    import channels
    return JSONResponse(await asyncio.to_thread(channels.overview, refresh))


@router.post("/api/channels/connect")
async def connect_channel(request: Request) -> JSONResponse:
    """Open the Google login on this PC and add the channel the user picks (optionally assign a role)."""
    import channels
    from upload import oauth_client_info
    body = await _body(request)
    role = body.get("role") or None
    if role and role not in channels.ROLES:
        return JSONResponse({"ok": False, "error": f"unknown role {role!r}"}, status_code=400)
    info = oauth_client_info()
    if not info["ok"]:
        return JSONResponse({"ok": False, "error": "client_secrets.json: " + info["message"]}, status_code=400)
    try:
        result = await asyncio.to_thread(channels.connect_new, role, bool(body.get("full")))
    except Exception as exc:
        msg = _login_error(exc)
        _core.logger.warning(f"Channel connect failed: {msg}")
        await _core._broadcast({"type": "log", "level": "ERROR", "text": f"Channel connect failed: {msg}"})
        return JSONResponse({"ok": False, "error": msg}, status_code=500)
    text = (f"{result['title']} was already connected — its login was refreshed. To add a DIFFERENT channel, "
            "press Connect again and pick the other account / brand channel on Google's screen."
            if result.get("already") else f"YouTube channel connected: {result['title']}")
    await _core._broadcast({"type": "log", "level": "INFO", "text": text})
    return JSONResponse({"ok": True, "message": text, **result})


def _login_error(exc: Exception) -> str:
    msg = str(exc) or type(exc).__name__
    if "NoneType" in msg or "timed out" in msg.lower() or "authorization_response" in msg:
        return ("The Google login was not completed within 3 minutes (the browser tab was closed, or Google showed "
                "an error page such as redirect_uri_mismatch or access blocked). Fix that, then try again.")
    if "10048" in msg or "Address already in use" in msg:
        return "Port 8090 is busy — another Google login window is still open. Close it, wait a minute, try again."
    if "access_denied" in msg:
        return ("Google refused access. In Google Cloud → OAuth consent screen → Test users, add the Google account "
                "you signed in with, then try again.")
    if "invalid_grant" in msg:
        return "Google rejected the login code (it expired). Please try again and finish the login within 3 minutes."
    return msg


@router.get("/api/google-workspace")
async def google_workspace_status() -> JSONResponse:
    import channels
    return JSONResponse(channels.workspace_status())


@router.post("/api/google-workspace/connect")
async def google_workspace_connect() -> JSONResponse:
    """Separate Google login for Drive backups + Sheets sync (never mixed with YouTube permissions)."""
    import channels
    from upload import oauth_client_info
    if not oauth_client_info()["ok"]:
        return JSONResponse({"ok": False, "error": "client_secrets.json is missing or unusable"}, status_code=400)
    try:
        await asyncio.to_thread(channels.connect_workspace)
    except Exception as exc:
        msg = _login_error(exc)
        _core.logger.warning(f"Drive & Sheets connect failed: {msg}")
        return JSONResponse({"ok": False, "error": msg}, status_code=500)
    await _core._broadcast({"type": "log", "level": "INFO", "text": "Google Drive & Sheets connected"})
    return JSONResponse({"ok": True, **channels.workspace_status()})


@router.post("/api/channels/{cid}/assign")
async def assign_channel(cid: str, request: Request) -> JSONResponse:
    """Body {"role": "main"|"meditation", "on": true|false}: make that pipeline upload to this channel."""
    import channels
    body = await _body(request)
    role = body.get("role")
    if role not in channels.ROLES or not channels.known(cid) or cid in channels.ROLES:
        return JSONResponse({"error": "unknown channel or role"}, status_code=400)
    current = channels.resolve(role)
    target = cid if body.get("on", True) else (None if current == cid else current)
    await asyncio.to_thread(channels.assign, role, target)
    await _core._broadcast({"type": "log", "level": "INFO",
                            "text": f"{channels.ROLE_LABELS[role]} now uploads to: "
                                    f"{channels.channel_title(target) if target else '(no channel)'}"})
    return JSONResponse({"ok": True, "assign": channels._read_registry()["assign"],
                         "channels": channels.list_channels()})


@router.post("/api/channels/{cid}/disconnect")
async def disconnect_channel(cid: str) -> JSONResponse:
    import channels
    if not channels.known(cid) or cid in channels.ROLES:
        return JSONResponse({"error": "unknown channel"}, status_code=404)
    title = channels.channel_title(cid)
    await asyncio.to_thread(channels.disconnect, cid)
    await _core._broadcast({"type": "log", "level": "INFO", "text": f"YouTube channel disconnected: {title}"})
    return JSONResponse({"ok": True, "channels": channels.list_channels()})


@router.get("/api/channels/{cid}/profile")
async def get_channel_profile(cid: str) -> JSONResponse:
    import channels
    try:
        cid = _cid(cid)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    return JSONResponse({"channel": cid, "profile": channels.load_profile(cid),
                         "connected": channels.is_connected(cid), "title": channels.channel_title(cid),
                         "roles": channels.roles_of(channels.resolve(cid) or cid)})


@router.post("/api/channels/{cid}/profile")
async def save_channel_profile(cid: str, request: Request) -> JSONResponse:
    import channels
    try:
        cid = _cid(cid)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    data = await _body(request)
    prof = await asyncio.to_thread(channels.save_profile, cid, data.get("profile", data))
    await _core._broadcast({"type": "log", "level": "INFO",
                            "text": f"Channel identity saved: {prof.get('name') or channels.channel_title(cid) or cid}"})
    return JSONResponse({"ok": True, "channel": cid, "profile": prof})


# ── channel SEO ─────────────────────────────────────────────────────────────────

@router.get("/api/channel-seo")
async def get_channel_seo(channel: str = "main") -> JSONResponse:
    """Return the last saved/applied channel SEO data for *channel*."""
    try:
        cid = _cid(channel)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    return JSONResponse({**_channel_seo_load(cid), "channel": cid})


def _fetch_live(cid: str) -> dict:
    """Live description, keywords, stats and the channel's best recent uploads (3 quota units)."""
    import shlex
    from datetime import datetime as _dt
    import channels
    yt = channels.youtube(cid)
    resp = yt.channels().list(part="snippet,brandingSettings,statistics,contentDetails", mine=True).execute()
    items = resp.get("items", [])
    if not items:
        return {"connected": False, "error": "No YouTube channel found for this Google account"}
    item = items[0]
    snippet, stats = item.get("snippet", {}), item.get("statistics", {})
    branding = item.get("brandingSettings", {}).get("channel", {})
    raw_kw = branding.get("keywords", "")
    try:
        kw_list = shlex.split(raw_kw) if raw_kw else []
    except ValueError:
        kw_list = [k.strip().strip('"') for k in raw_kw.split('"') if k.strip()]
    top: list[dict] = []
    try:
        uploads = item["contentDetails"]["relatedPlaylists"]["uploads"]
        ids = [x["contentDetails"]["videoId"] for x in yt.playlistItems().list(
            part="contentDetails", playlistId=uploads, maxResults=50).execute().get("items", [])]
        if ids:
            vids = yt.videos().list(part="snippet,statistics", id=",".join(ids)).execute().get("items", [])
            vids.sort(key=lambda v: -int(v.get("statistics", {}).get("viewCount", 0)))
            top = [{"title": v["snippet"]["title"], "views": int(v["statistics"].get("viewCount", 0))}
                   for v in vids[:8]]
    except Exception as exc:
        _core.logger.info(f"Channel SEO: top videos unavailable ({type(exc).__name__})")
    title = snippet.get("title", "")
    if title:
        channels.remember_title(cid, title)
    return {
        "connected": True, "channel": cid, "channel_id": item["id"], "channel_name": title,
        "description": branding.get("description", "") or snippet.get("description", ""),
        "keywords": kw_list, "country": branding.get("country", ""),
        "subscribers": int(stats.get("subscriberCount", 0) or 0),
        "video_count": int(stats.get("videoCount", 0) or 0),
        "view_count": int(stats.get("viewCount", 0) or 0),
        "top_videos": top, "fetched_at": _dt.utcnow().isoformat(),
    }


@router.get("/api/channel-seo/current")
async def fetch_current_channel_seo(channel: str = "main") -> JSONResponse:
    """Fetch the LIVE channel description + keywords + stats for *channel* from YouTube."""
    import channels
    try:
        cid = _cid(channel)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    if not channels.is_connected(cid):
        return _not_connected(cid)
    try:
        result = await asyncio.to_thread(_fetch_live, cid)
    except Exception as exc:
        msg = str(exc)
        if "invalid_grant" in msg or "expired or revoked" in msg:
            msg = "The channel login expired — reconnect the channel, then try again."
        _core.logger.error(f"Channel SEO current fetch ({cid}): {type(exc).__name__}: {exc}")
        return JSONResponse({"connected": False, "error": f"{msg}"}, status_code=500)
    return JSONResponse(result, status_code=200 if result.get("connected") else 500)


_ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_grade": {"type": "string", "enum": ["A", "B", "C", "D", "F"]},
        "overall_score": {"type": "integer"},
        "description_issues": {"type": "array", "items": {"type": "string"}},
        "keyword_issues": {"type": "array", "items": {"type": "string"}},
        "missing_elements": {"type": "array", "items": {"type": "string"}},
        "strengths": {"type": "array", "items": {"type": "string"}},
        "priority_fixes": {"type": "array", "items": {"type": "string"}},
        "verdict": {"type": "string"},
    },
    "required": ["overall_grade", "overall_score", "description_issues", "keyword_issues",
                 "missing_elements", "strengths", "priority_fixes", "verdict"],
    "additionalProperties": False,
}

_GENERATE_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "improvement_notes": {"type": "array", "items": {"type": "string"}},
        "trailer_hook": {"type": "string"},
        "banner_tagline": {"type": "string"},
        "about_links": {"type": "array", "items": {
            "type": "object", "properties": {"label": {"type": "string"}, "note": {"type": "string"}},
            "required": ["label", "note"], "additionalProperties": False}},
        "featured_sections": {"type": "array", "items": {
            "type": "object", "properties": {"title": {"type": "string"}, "type": {"type": "string"},
                                             "note": {"type": "string"}},
            "required": ["title", "type", "note"], "additionalProperties": False}},
        "seo_tips": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["description", "keywords", "improvement_notes", "trailer_hook", "banner_tagline",
                 "about_links", "featured_sections", "seo_tips"],
    "additionalProperties": False,
}

_SEO_SYSTEM = ("You are a YouTube channel SEO expert. You write for real viewers first: clear, specific, "
               "trustworthy, never spammy keyword stuffing. For relaxation / sleep / meditation channels never "
               "make medical or health claims (no cure, treat, heal insomnia/anxiety).")


@router.post("/api/channel-seo/analyze")
async def analyze_channel_seo(request: Request) -> JSONResponse:
    """Step 1: audit the channel's current description + keywords against its identity."""
    import channels
    from claude_json import ClaudeUnavailable, ask_json
    body = await _body(request)
    try:
        cid = _cid(body.get("channel"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    current_desc = str(body.get("current_description", "") or "")
    current_kws = [str(k) for k in (body.get("current_keywords") or [])]
    prompt = (
        f"Audit this YouTube channel's SEO.\n\nCHANNEL IDENTITY (what the channel is meant to be):\n"
        f"{channels.profile_brief(cid)}\n\n"
        f"CURRENT CHANNEL DESCRIPTION:\n\"\"\"\n{current_desc or '(empty — no description set)'}\n\"\"\"\n\n"
        f"CURRENT CHANNEL KEYWORDS: {', '.join(current_kws) if current_kws else '(none)'}\n\n"
        "Identify every issue: mismatch with the channel identity, missing search terms its audience uses, "
        "weak first 150 characters, missing schedule / call to subscribe, keyword problems. overall_score is "
        "0-100. Be specific and actionable; if the description is empty, say so clearly."
    )
    try:
        analysis = await asyncio.to_thread(ask_json, _ANALYSIS_SCHEMA, prompt, "channel_seo_analyze",
                                           _SEO_SYSTEM, "medium", keyword=f"channel_seo:{cid}")
    except ClaudeUnavailable as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    analysis["overall_score"] = max(0, min(100, int(analysis.get("overall_score") or 0)))
    return JSONResponse({**analysis, "channel": cid})


@router.post("/api/channel-seo/generate")
async def generate_channel_seo(request: Request) -> JSONResponse:
    """Step 2: write a fully optimized description + keywords for the channel."""
    import channels
    from claude_json import ClaudeUnavailable, ask_json
    body = await _body(request)
    try:
        cid = _cid(body.get("channel"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    prof = channels.load_profile(cid)
    channel_name = str(body.get("channel_name") or prof.get("name") or channels.channel_title(cid) or "My Channel")
    top_videos = body.get("top_videos") or []
    current_description = str(body.get("current_description", "") or "")
    current_keywords = [str(k) for k in (body.get("current_keywords") or [])]
    analysis = body.get("analysis") or {}
    custom_notes = str(body.get("custom_notes", "") or "")
    top_txt = "\n".join(f"  - {v.get('title') or v.get('keyword') or v.get('slug', '')}: {v.get('views', 0)} views"
                        for v in top_videos[:8] if isinstance(v, dict)) or "  (no data yet)"
    current_block = (
        f"CURRENT DESCRIPTION (improve this):\n\"\"\"{current_description}\"\"\"\n"
        f"CURRENT KEYWORDS: {', '.join(current_keywords) or '(none)'}\n"
        f"ISSUES TO FIX: {'; '.join(analysis.get('priority_fixes', [])) if isinstance(analysis, dict) else ''}\n"
        if current_description else "The channel has no description yet — write one from scratch.\n")
    prompt = (
        f"Write fully optimized channel SEO for this YouTube channel.\n\nCHANNEL IDENTITY:\n{channels.profile_brief(cid)}\n"
        f"Channel name on YouTube: {channel_name}\n"
        f"Stats: {int(body.get('subscriber_count', 0) or 0)} subscribers, {int(body.get('video_count', 0) or 0)} videos\n"
        f"Most-viewed recent uploads (real data):\n{top_txt}\n\n{current_block}"
        f"{'Extra notes from the owner: ' + custom_notes if custom_notes else ''}\n\n"
        "Rules:\n- description: 800-1000 characters, in the channel's language and tone. Open with the value for "
        "the viewer and the main search phrase in the first 150 characters; weave in 8-12 keywords naturally; "
        "mention the upload schedule; end with a call to subscribe. Human-readable, not spammy. No '<' or '>'.\n"
        "- keywords: exactly 15, broad + long-tail, most important first, matching what this audience searches.\n"
        "- improvement_notes: what changed vs the current version and why.\n"
        "- trailer_hook: a 30-second channel trailer hook (problem → what the channel gives → who it's for → CTA).\n"
        "- banner_tagline: max 8 words. about_links: links worth adding (use the profile's links if any). "
        "featured_sections: playlists/sections to feature (type 'playlist' or 'channel'). seo_tips: 5 tips."
    )
    try:
        seo = await asyncio.to_thread(ask_json, _GENERATE_SCHEMA, prompt, "channel_seo", _SEO_SYSTEM, "high",
                                      keyword=f"channel_seo:{cid}")
    except ClaudeUnavailable as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    seo["description"] = clean_channel_description(seo.get("description", ""))
    seo["keywords"] = [k for k in (seo.get("keywords") or []) if str(k).strip()][:20]
    previous = _channel_seo_load(cid)
    result = {
        **seo,
        "generated_at": __import__("datetime").datetime.utcnow().isoformat(),
        "applied": False, "channel": cid, "channel_name": channel_name, "niche": prof.get("niche", ""),
        "current_description": current_description, "current_keywords": current_keywords,
        "history": previous.get("history", []),            # keep the undo history across generations
    }
    _channel_seo_save(result, cid)
    return JSONResponse(result)


@router.post("/api/channel-seo/apply")
async def apply_channel_seo(request: Request) -> JSONResponse:
    """Push the description + keywords to the live channel (brandingSettings)."""
    import channels
    body = await _body(request)
    try:
        cid = _cid(body.get("channel"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    if not channels.is_connected(cid):
        return _not_connected(cid)
    desc = str(body.get("description", "") or "").strip()
    keywords = body.get("keywords", []) or []
    if not desc:
        return JSONResponse({"error": "description is required"}, status_code=400)
    try:
        yt = await asyncio.to_thread(channels.youtube, cid)
        ch_resp = await asyncio.to_thread(
            lambda: yt.channels().list(part="id,brandingSettings", mine=True).execute())
        items = ch_resp.get("items", [])
        if not items:
            return JSONResponse({"error": "Could not fetch channel"}, status_code=500)
        channel_id = items[0]["id"]
        branding = items[0].get("brandingSettings", {})
        ch_branding = dict(branding.get("channel", {}))
        previous = {"description": ch_branding.get("description", ""),
                    "keywords": ch_branding.get("keywords", "")}
        ch_branding["description"] = clean_channel_description(desc)
        if keywords:
            ch_branding["keywords"] = format_channel_keywords(keywords)
        await asyncio.to_thread(lambda: yt.channels().update(
            part="brandingSettings",
            body={"id": channel_id, "brandingSettings": {**branding, "channel": ch_branding}},
        ).execute())
        saved = _channel_seo_load(cid)
        saved["applied"] = True
        saved["applied_at"] = __import__("datetime").datetime.utcnow().isoformat()
        saved["applied_description"] = desc
        saved["applied_keywords"] = keywords
        saved.setdefault("history", []).append({"at": saved["applied_at"], "previous": previous})
        saved["history"] = saved["history"][-10:]
        _channel_seo_save(saved, cid)
        await _core._broadcast({"type": "log", "level": "INFO",
                                "text": f"✅ Channel SEO applied to {channels.channel_title(cid) or cid} — "
                                        "description + keywords updated"})
        return JSONResponse({"ok": True, "channel": cid, "channel_id": channel_id})
    except Exception as exc:
        _core.logger.error(f"Channel SEO apply error ({cid}): {exc}")
        return JSONResponse({"error": str(exc)}, status_code=500)


_MAX_CHANNEL_DESCRIPTION = 1000
_MAX_CHANNEL_KEYWORDS_CHARS = 500


def clean_channel_description(desc: str) -> str:
    """YouTube rejects '<' / '>' in channel descriptions and caps them at 1,000 chars."""
    desc = desc.replace("<", "").replace(">", "").strip()
    if len(desc) > _MAX_CHANNEL_DESCRIPTION:
        cut = desc[:_MAX_CHANNEL_DESCRIPTION]
        desc = cut[: cut.rfind(" ")] if " " in cut[-50:] else cut
    return desc


def format_channel_keywords(keywords: list) -> str:
    """Space-separated, multi-word keywords quoted, within YouTube's 500-character limit."""
    out: list[str] = []
    for k in keywords:
        k = str(k).replace('"', "").replace("<", "").replace(">", "").strip()
        if not k:
            continue
        token = f'"{k}"' if " " in k else k
        if len(" ".join(out + [token])) > _MAX_CHANNEL_KEYWORDS_CHARS:
            break
        out.append(token)
    return " ".join(out)


@router.post("/api/channel-seo/revert")
async def revert_channel_seo(request: Request, channel: str = "") -> JSONResponse:
    """Undo the last apply: restore the channel description + keywords saved before it."""
    import channels
    body = await _body(request)
    try:
        cid = _cid(channel or body.get("channel"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    if not channels.is_connected(cid):
        return _not_connected(cid)
    saved = _channel_seo_load(cid)
    history = saved.get("history") or []
    if not history:
        return JSONResponse({"error": "nothing to revert — no previous channel SEO was recorded"}, status_code=404)
    previous = history[-1]["previous"]
    try:
        yt = await asyncio.to_thread(channels.youtube, cid)
        ch_resp = await asyncio.to_thread(
            lambda: yt.channels().list(part="id,brandingSettings", mine=True).execute())
        items = ch_resp.get("items", [])
        if not items:
            return JSONResponse({"error": "Could not fetch channel"}, status_code=500)
        branding = items[0].get("brandingSettings", {})
        ch = dict(branding.get("channel", {}))
        ch["description"] = previous.get("description", "")
        ch["keywords"] = previous.get("keywords", "")
        await asyncio.to_thread(lambda: yt.channels().update(
            part="brandingSettings",
            body={"id": items[0]["id"], "brandingSettings": {**branding, "channel": ch}},
        ).execute())
        saved["history"] = history[:-1]
        saved["applied"] = bool(saved["history"])
        _channel_seo_save(saved, cid)
        await _core._broadcast({"type": "log", "level": "INFO",
                                "text": "↩️ Channel SEO reverted — previous description + keywords restored"})
        return JSONResponse({"ok": True, "channel": cid})
    except Exception as exc:
        _core.logger.error(f"Channel SEO revert error ({cid}): {exc}")
        return JSONResponse({"error": str(exc)}, status_code=500)


@router.get("/api/channel-seo/score")
async def score_channel_seo(request: Request) -> JSONResponse:
    """
    Score the current channel description and keywords against SEO best practices.
    Returns a score (0-100) with breakdown and tips.
    """
    desc     = request.query_params.get("description", "")
    keywords = request.query_params.get("keywords", "")

    score    = 0
    issues   = []
    tips     = []

    # Length check (ideal 700-1000 chars)
    dlen = len(desc)
    if dlen >= 700:
        score += 20
    elif dlen >= 400:
        score += 12
        tips.append("Expand to 700-1000 characters for maximum SEO impact")
    else:
        score += 4
        issues.append(f"Description too short ({dlen} chars) — aim for 700-1000")

    # Has CTA
    cta_words = ["subscribe", "hit the bell", "click subscribe", "join us", "follow"]
    if any(w in desc.lower() for w in cta_words):
        score += 15
    else:
        issues.append("Missing subscribe CTA in description")

    # Has upload schedule mention
    schedule_words = ["every week", "weekly", "every day", "daily", "every month", "monday", "tuesday", "wednesday", "thursday", "friday"]
    if any(w in desc.lower() for w in schedule_words):
        score += 10
    else:
        tips.append("Mention your upload schedule to set viewer expectations")

    # Has links / social mention
    link_words = ["instagram", "twitter", "tiktok", "link in", "discord", "newsletter", "website", "check out"]
    if any(w in desc.lower() for w in link_words):
        score += 10
    else:
        tips.append("Add social media links or community links")

    # Keywords present in description
    kw_list = [k.strip().lower() for k in keywords.split(",") if k.strip()]
    kws_in_desc = sum(1 for k in kw_list if k in desc.lower())
    if kw_list:
        kw_ratio = kws_in_desc / len(kw_list)
        score += int(kw_ratio * 20)
        if kw_ratio < 0.3:
            tips.append("Embed more of your keywords naturally in the description")

    # Keywords count
    if len(kw_list) >= 12:
        score += 15
    elif len(kw_list) >= 8:
        score += 10
        tips.append("Add more keywords (aim for 12-15)")
    elif len(kw_list) > 0:
        score += 5
        issues.append(f"Only {len(kw_list)} keywords — add more (12-15 ideal)")
    else:
        issues.append("No keywords provided")

    # First 150 chars are most important (appear in Google snippets)
    if desc and len(desc) > 0:
        first_150 = desc[:150].lower()
        niche_words = keywords.lower().split(",")[:3] if keywords else []
        if any(nw.strip() in first_150 for nw in niche_words):
            score += 10
        else:
            tips.append("Put your most important keyword in the first 150 characters")

    score = min(100, score)
    grade = "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 else "D"

    return JSONResponse({
        "score":  score,
        "grade":  grade,
        "issues": issues,
        "tips":   tips,
        "length": dlen,
        "kw_count": len(kw_list),
        "kws_in_desc": kws_in_desc,
    })
