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
    if type(exc).__name__ == "LoginPortBusy":
        return msg
    if "10048" in msg or "Address already in use" in msg:
        return "The Google login port is busy — another Google login window is still open. Close it, wait a minute, try again."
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
        "top_videos": top, "fetched_at": _dt.now(__import__("datetime").timezone.utc).replace(tzinfo=None).isoformat(),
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
        "weak first 150 characters, missing schedule / call to subscribe, keyword problems.\n"
        "Score with this rubric, exactly. Start at 100. Subtract 15 if the description is empty or shorter than "
        "700 characters (an empty description scores 0). Subtract 10 for each missing item: a call to subscribe; "
        "the upload schedule; a 'check out' or link line. Subtract 5 for each of the first five current keywords "
        "that is not in the description word-for-word (at most 25). Subtract 15 if none of the first three current "
        "keywords is in the first 150 characters. Subtract up to 10 if the text does not match the channel "
        "identity. If nothing is missing, overall_score is 100. overall_grade is A for 85+, B for 70+, C for 50+, "
        "D below.\n"
        "Be specific and actionable; if the description is empty, say so clearly."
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
        "Rules:\n- description: 700-820 characters, in the channel's language and tone. Open with the value for "
        "the viewer and put the first keyword word-for-word in the first 150 characters. Use EVERY keyword from "
        "your keyword list word-for-word at least once (same words, same order), woven naturally into sentences. "
        "State the upload schedule with the words 'every day' or 'every week'. Include one sentence that starts "
        "with 'Check out'. End with a call to subscribe. Human-readable, not spammy. No '<' or '>'.\n"
        "- keywords: exactly 15, broad + long-tail, most important first, matching what this audience searches; "
        "each one must be a phrase that also appears in the description.\n"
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
    # Complete whatever the model left out, so the result satisfies the whole checklist (rate_channel_seo).
    seo["description"], seo["keywords"] = complete_channel_seo(
        str(seo.get("description", "")), [k for k in (seo.get("keywords") or []) if str(k).strip()],
        schedule=str(prof.get("upload_schedule") or ""))
    rating = rate_channel_seo(seo["description"], seo["keywords"])
    seo["seo_score"] = rating["score"]
    seo["seo_missing_keywords"] = rating["missing_keywords"]
    previous = _channel_seo_load(cid)
    result = {
        **seo,
        "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).replace(tzinfo=None).isoformat(),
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
        saved["applied_at"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).replace(tzinfo=None).isoformat()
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


_CTA_WORDS = ("subscribe", "hit the bell", "click subscribe", "join us", "follow")
_SCHEDULE_WORDS = ("every week", "weekly", "every day", "daily", "every month",
                   "monday", "tuesday", "wednesday", "thursday", "friday")
_LINK_WORDS = ("instagram", "twitter", "tiktok", "link in", "discord", "newsletter", "website", "check out")
_FILLER_LINES = (
    "Every video is made with care, so you can press play and enjoy.",
    "Save the videos you like so you can come back to them anytime.",
    "Thank you for watching, and for being part of this community.",
    "New viewers can start with any video, because each one stands on its own.",
    "Play them in the background while you read, work, study or rest.",
    "Tell us in the comments what you would like to see next.",
)


def rate_channel_seo(desc: str, keywords) -> dict:
    """
    Score a channel description and its keywords with the dashboard's checklist (0-100):
    length 700+, a call to subscribe, the upload schedule, a link / "check out" line, every keyword
    in the text, at least 12 keywords, and a top keyword in the first 150 characters.
    *keywords* is a comma-separated string or a list.
    """
    desc = str(desc or "")
    items = keywords.split(",") if isinstance(keywords, str) else list(keywords or [])
    kw_list = [str(k).strip().lower() for k in items if str(k).strip()]
    low = desc.lower()
    score, issues, tips = 0, [], []

    if len(desc) >= 700:
        score += 20
    elif len(desc) >= 400:
        score += 12
        tips.append("Expand to 700-1000 characters for maximum SEO impact")
    else:
        score += 4
        issues.append(f"Description too short ({len(desc)} chars) — aim for 700-1000")
    if any(w in low for w in _CTA_WORDS):
        score += 15
    else:
        issues.append("Missing subscribe CTA in description")
    if any(w in low for w in _SCHEDULE_WORDS):
        score += 10
    else:
        tips.append("Mention your upload schedule to set viewer expectations")
    if any(w in low for w in _LINK_WORDS):
        score += 10
    else:
        tips.append("Add social media links or community links")

    missing = [k for k in kw_list if k not in low]
    if kw_list:
        score += int((len(kw_list) - len(missing)) / len(kw_list) * 20)
        if len(missing) > len(kw_list) * 0.7:
            tips.append("Embed more of your keywords naturally in the description")
    if len(kw_list) >= 12:
        score += 15
    elif len(kw_list) >= 8:
        score += 10
        tips.append("Add more keywords (aim for 12-15)")
    elif kw_list:
        score += 5
        issues.append(f"Only {len(kw_list)} keywords — add more (12-15 ideal)")
    else:
        issues.append("No keywords provided")
    if desc:
        first_150 = low[:150]
        if any(k in first_150 for k in kw_list[:3]):
            score += 10
        else:
            tips.append("Put your most important keyword in the first 150 characters")

    score = min(100, score)
    return {
        "score": score,
        "grade": "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 else "D",
        "issues": issues,
        "tips": tips,
        "length": len(desc),
        "kw_count": len(kw_list),
        "kws_in_desc": len(kw_list) - len(missing),
        "missing_keywords": missing,
    }


def _join_and(items: list[str]) -> str:
    items = [str(i).strip() for i in items if str(i).strip()]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def complete_channel_seo(desc: str, keywords: list, schedule: str = "") -> tuple[str, list[str]]:
    """
    Make a channel description satisfy every point of the checklist without changing what it says:
    the top keywords open the text, every keyword appears word-for-word, the upload schedule, a
    "Check out" line and the call to subscribe are there, and the length stays within 700-1000.
    Returns (description, keywords).
    """
    d = re.sub(r"[ \t]*\n[ \t]*", "\n", clean_channel_description(str(desc or ""))).strip()
    seen, kws = set(), []
    for k in keywords or []:
        k = str(k).replace('"', "").replace("<", "").replace(">", "").strip()
        if k and k.lower() not in seen:
            seen.add(k.lower())
            kws.append(k)
    kws = kws[:15]

    def carries_required_text(sentence: str) -> bool:
        low = sentence.lower()
        return (any(k in low for k in seen)
                or any(w in low for w in _CTA_WORDS + _SCHEDULE_WORDS + _LINK_WORDS))

    if kws and not any(k.lower() in d[:150].lower() for k in kws[:3]):
        opener = _join_and(kws[:3])
        d = opener[:1].upper() + opener[1:] + ". " + d
    missing = [k for k in kws if k.lower() not in d.lower()]
    if missing:
        lead = "You'll also find " if len(missing) <= 3 else "More to explore here: "
        d = d.rstrip() + " " + lead + _join_and(missing) + "."
    cadence = next((w for w in ("every day", "daily", "every week", "weekly") if w in str(schedule or "").lower()), "")
    low = d.lower()
    if not any(w in low for w in _SCHEDULE_WORDS):
        d = d.rstrip() + f" New videos {cadence or 'every week'}."
    if not any(w in low for w in _LINK_WORDS):
        d = d.rstrip() + " Check out our playlists to find the right video for you."
    if not any(w in d.lower() for w in _CTA_WORDS):
        d = d.rstrip() + " Subscribe and turn on notifications so you never miss a new video."

    # Too long for YouTube: drop the sentences that carry nothing required, last ones first.
    if len(d) > _MAX_CHANNEL_DESCRIPTION:
        parts = re.split(r"(?<=[.!?])\s+", d)
        for i in range(len(parts) - 1, 0, -1):
            if len(d) <= _MAX_CHANNEL_DESCRIPTION:
                break
            if not carries_required_text(parts[i]):
                parts[i] = ""
        d = re.sub(r"[ \t]{2,}", " ", " ".join(p for p in parts if p)).strip()
    line = 0
    while len(d) < 700 and line < len(_FILLER_LINES):
        d = d.rstrip() + " " + _FILLER_LINES[line]
        line += 1
    for k in kws:                                    # still short: one plain sentence per keyword
        if len(d) >= 700:
            break
        d = d.rstrip() + f" Looking for {k}? You will find it here."
    return clean_channel_description(d), kws


@router.post("/api/channel-seo/complete")
async def complete_seo(request: Request) -> JSONResponse:
    """Complete an (edited) description + keywords so they satisfy the whole checklist. No AI call."""
    body = await _body(request)
    desc = str(body.get("description", "") or "")
    if not desc.strip():
        return JSONResponse({"error": "description is required"}, status_code=400)
    import channels
    try:
        prof = channels.load_profile(_cid(body.get("channel")))
    except Exception:
        prof = {}
    new_desc, new_kws = complete_channel_seo(desc, [str(k) for k in (body.get("keywords") or [])],
                                             schedule=str((prof or {}).get("upload_schedule") or ""))
    return JSONResponse({"description": new_desc, "keywords": new_kws,
                         **rate_channel_seo(new_desc, new_kws)})


@router.get("/api/channel-seo/score")
async def score_channel_seo(request: Request) -> JSONResponse:
    """
    Score the current channel description and keywords against SEO best practices.
    Returns a score (0-100) with breakdown and tips.
    """
    return JSONResponse(rate_channel_seo(request.query_params.get("description", ""),
                                         request.query_params.get("keywords", "")))
