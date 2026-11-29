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


def _channel_seo_load() -> dict:
    import state_store
    return state_store.load("channel_seo", {}, legacy=_CHANNEL_SEO_FILE)


def _channel_seo_save(data: dict) -> None:
    import state_store
    state_store.save("channel_seo", data)


@router.get("/api/channel-seo")
async def get_channel_seo() -> JSONResponse:
    """Return the last saved/applied channel SEO data."""
    return JSONResponse(_channel_seo_load())


@router.get("/api/channel-seo/current")
async def fetch_current_channel_seo() -> JSONResponse:
    """
    Fetch the LIVE channel description + keywords directly from YouTube API.
    All work runs in a thread (same pattern as _fetch_full_analytics) to avoid
    blocking the event loop with synchronous googleapiclient discovery calls.
    """
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"error": "YouTube not connected", "connected": False}, status_code=400)

    def _do_fetch() -> dict:
        import shlex
        import traceback
        from datetime import datetime as _dt
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build as _build
        from upload import SCOPES

        try:
            creds = Credentials.from_authorized_user_file(str(YOUTUBE_TOKEN_FILE), SCOPES)
            yt    = _build("youtube", "v3", credentials=creds)
            resp  = yt.channels().list(
                part="snippet,brandingSettings,statistics",
                mine=True,
            ).execute()

            items = resp.get("items", [])
            if not items:
                return {"connected": False, "error": "No channel found for this account"}

            item     = items[0]
            snippet  = item.get("snippet", {})
            branding = item.get("brandingSettings", {}).get("channel", {})
            stats    = item.get("statistics", {})

            raw_kw = branding.get("keywords", "")
            try:
                kw_list = shlex.split(raw_kw) if raw_kw else []
            except Exception:
                kw_list = [k.strip().strip('"') for k in raw_kw.split('"') if k.strip()]

            return {
                "connected":    True,
                "channel_id":   item["id"],
                "channel_name": snippet.get("title", ""),
                "description":  branding.get("description", "") or snippet.get("description", ""),
                "keywords":     kw_list,
                "country":      branding.get("country", ""),
                "subscribers":  int(stats.get("subscriberCount", 0)),
                "video_count":  int(stats.get("videoCount", 0)),
                "view_count":   int(stats.get("viewCount", 0)),
                "fetched_at":   _dt.utcnow().isoformat(),
            }
        except Exception as exc:
            tb = traceback.format_exc()
            _core.logger.error(f"Channel SEO current fetch (thread): {exc}\n{tb}")
            return {"connected": False, "error": f"{type(exc).__name__}: {exc}"}

    result = await asyncio.to_thread(_do_fetch)
    if result.get("connected"):
        return JSONResponse(result)
    return JSONResponse(result, status_code=500)


@router.post("/api/channel-seo/analyze")
async def analyze_channel_seo(request: Request) -> JSONResponse:
    """
    Step 1: Analyze the current channel SEO and identify what's wrong.
    Returns structured analysis without generating a replacement yet.
    """
    body = await request.json()
    current_desc = body.get("current_description", "")
    current_kws  = body.get("current_keywords", [])

    try:
        import anthropic
        from config import ANTHROPIC_API_KEY, CLAUDE_MODEL
        from cost_tracker import record_call

        kw_str = ", ".join(current_kws) if current_kws else "(none)"
        prompt = f"""You are a YouTube SEO expert. Analyze this channel's current SEO and identify ALL issues and improvements needed.

CURRENT CHANNEL DESCRIPTION:
\"\"\"
{current_desc or "(empty — no description set)"}
\"\"\"

CURRENT CHANNEL KEYWORDS: {kw_str}

Return a JSON object with this exact structure (no markdown, just JSON):
{{
  "overall_grade": "A|B|C|D|F",
  "overall_score": 0-100,
  "description_issues": ["issue 1", "issue 2", ...],
  "keyword_issues": ["issue 1", "issue 2", ...],
  "missing_elements": ["what is missing", ...],
  "strengths": ["what is already good", ...],
  "priority_fixes": ["Most important fix", "Second fix", "Third fix"],
  "verdict": "One sentence summary of current state and what must be fixed"
}}

Be specific and actionable. If description is empty, say so clearly."""

        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        resp   = await asyncio.to_thread(
            client.messages.create,
            model=CLAUDE_MODEL,
            max_tokens=800,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw)

        analysis = json.loads(raw)
        try:
            record_call(stage="channel_seo_analyze", keyword="channel_seo",
                        model=CLAUDE_MODEL, input_tokens=resp.usage.input_tokens,
                        output_tokens=resp.usage.output_tokens)
        except Exception:
            pass
        return JSONResponse(analysis)

    except Exception as exc:
        _core.logger.error(f"Channel SEO analyze: {exc}")
        return JSONResponse({"error": str(exc)}, status_code=500)


@router.post("/api/channel-seo/generate")
async def generate_channel_seo(request: Request) -> JSONResponse:
    """
    Step 2: Generate fully optimized channel SEO content.
    Accepts current description/keywords so Claude can see what exists and improve it.
    """
    body = await request.json()
    niche                = body.get("niche", "") or ""
    channel_name         = body.get("channel_name", "") or "My Channel"
    seed_topics          = body.get("seed_topics", []) or []
    top_videos           = body.get("top_videos", []) or []
    subscriber_count     = int(body.get("subscriber_count", 0))
    video_count          = int(body.get("video_count", 0))
    custom_notes         = body.get("custom_notes", "") or ""
    current_description  = body.get("current_description", "") or ""
    current_keywords     = body.get("current_keywords", []) or []
    analysis             = body.get("analysis", {}) or {}

    try:
        import anthropic
        from config import ANTHROPIC_API_KEY, CLAUDE_MODEL, CHANNEL_NICHE
        from cost_tracker import record_call

        effective_niche = niche or CHANNEL_NICHE
        topics_str      = ", ".join(seed_topics[:10]) if seed_topics else effective_niche
        top_vids_str    = "\n".join(
            f"  - {v.get('keyword', v.get('slug',''))}: {v.get('views', 0)} views"
            for v in top_videos[:5]
        ) if top_videos else "  (no data yet)"

        current_block = ""
        if current_description:
            current_block = f"""
CURRENT DESCRIPTION (what the channel has now — improve this):
\"\"\"{current_description}\"\"\"

CURRENT KEYWORDS: {', '.join(current_keywords) if current_keywords else '(none)'}

ANALYSIS ISSUES TO FIX: {'; '.join(analysis.get('priority_fixes', [])) if analysis else ''}
"""

        prompt = f"""You are a YouTube channel SEO expert. Generate fully optimized channel content.
{current_block}
Channel Name: {channel_name}
Niche: {effective_niche}
Stats: {subscriber_count} subscribers, {video_count} videos published
Seed topics: {topics_str}
Top performing videos (real YouTube data):
{top_vids_str}
{f"Notes: {custom_notes}" if custom_notes else ""}

{"TASK: The current description has problems. Write a SIGNIFICANTLY BETTER version that fixes all identified issues." if current_description else "TASK: The channel has no description. Write a complete optimized version from scratch."}

Return ONLY valid JSON (no markdown):
{{
  "description": "800-1000 character channel description. Open with value proposition. Embed 8-12 keywords naturally. Mention upload frequency. Close with subscribe CTA. Must be human-readable, NOT spammy.",
  "keywords": ["kw1","kw2",...],
  "improvement_notes": ["What was changed vs current and why", "..."],
  "trailer_hook": "30-second spoken channel trailer hook. Problem → solution → who it's for → CTA.",
  "banner_tagline": "Max 8 words. Punchy. Memorable.",
  "about_links": [{{"label": "...", "note": "..."}}],
  "featured_sections": [{{"title": "...", "type": "playlist|channel", "note": "..."}}],
  "seo_tips": ["Tip 1", "Tip 2", "Tip 3", "Tip 4", "Tip 5"]
}}

keywords: exactly 15 entries, mix broad + long-tail, ordered by search volume importance."""

        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        resp   = await asyncio.to_thread(
            client.messages.create,
            model=CLAUDE_MODEL,
            max_tokens=2200,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw)

        seo_data = json.loads(raw)
        try:
            record_call(stage="channel_seo", keyword="channel_seo",
                        model=CLAUDE_MODEL, input_tokens=resp.usage.input_tokens,
                        output_tokens=resp.usage.output_tokens)
        except Exception:
            pass

        result = {
            **seo_data,
            "generated_at":       __import__("datetime").datetime.utcnow().isoformat(),
            "applied":            False,
            "channel_name":       channel_name,
            "niche":              effective_niche,
            "current_description": current_description,
            "current_keywords":   current_keywords,
        }
        _channel_seo_save(result)
        return JSONResponse(result)

    except json.JSONDecodeError as exc:
        return JSONResponse({"error": f"AI returned invalid JSON: {exc}", "raw": raw[:500]}, status_code=500)
    except Exception as exc:
        _core.logger.error(f"Channel SEO generate error: {exc}")
        return JSONResponse({"error": str(exc)}, status_code=500)


@router.post("/api/channel-seo/apply")
async def apply_channel_seo(request: Request) -> JSONResponse:
    """
    Apply the generated SEO data to the live YouTube channel via API:
    - Updates channel description (brandingSettings.channel.description)
    - Updates channel keywords (brandingSettings.channel.keywords)
    """
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"error": "YouTube not connected"}, status_code=400)

    body      = await request.json()
    desc      = body.get("description", "").strip()
    keywords  = body.get("keywords", [])

    if not desc:
        return JSONResponse({"error": "description is required"}, status_code=400)

    try:
        # Same authenticated client as uploads: correct scopes (the token was
        # never granted youtube.force-ssl, which made refreshes fail), and an
        # expired token is refreshed and saved.
        from upload import get_youtube_service
        yt = await asyncio.to_thread(get_youtube_service)

        # Fetch current channel ID
        ch_resp = await asyncio.to_thread(
            lambda: yt.channels().list(part="id,brandingSettings", mine=True).execute()
        )
        items = ch_resp.get("items", [])
        if not items:
            return JSONResponse({"error": "Could not fetch channel"}, status_code=500)

        channel_id = items[0]["id"]
        # Build update body — preserve existing fields, only patch description + keywords
        branding = items[0].get("brandingSettings", {})
        ch_branding = dict(branding.get("channel", {}))
        # Keep what was there so the change can be undone (POST /api/channel-seo/revert).
        previous = {"description": ch_branding.get("description", ""),
                    "keywords": ch_branding.get("keywords", "")}
        ch_branding["description"] = clean_channel_description(desc)
        if keywords:
            ch_branding["keywords"] = format_channel_keywords(keywords)

        update_body = {
            "id": channel_id,
            "brandingSettings": {
                **branding,
                "channel": ch_branding,
            },
        }

        result = await asyncio.to_thread(
            lambda: yt.channels().update(
                part="brandingSettings",
                body=update_body,
            ).execute()
        )

        # Save applied state
        saved = _channel_seo_load()
        saved["applied"] = True
        saved["applied_at"] = __import__("datetime").datetime.utcnow().isoformat()
        saved["applied_description"] = desc
        saved["applied_keywords"] = keywords
        saved.setdefault("history", []).append({"at": saved["applied_at"], "previous": previous})
        saved["history"] = saved["history"][-10:]
        _channel_seo_save(saved)

        await _core._broadcast({"type": "log", "level": "INFO",
                          "text": "✅ Channel SEO applied to YouTube — description + keywords updated"})
        return JSONResponse({"ok": True, "channel_id": channel_id})

    except Exception as exc:
        _core.logger.error(f"Channel SEO apply error: {exc}")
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
async def revert_channel_seo() -> JSONResponse:
    """Undo the last apply: restore the channel description + keywords saved before it."""
    if not YOUTUBE_TOKEN_FILE.exists():
        return JSONResponse({"error": "YouTube not connected"}, status_code=400)
    saved = _channel_seo_load()
    history = saved.get("history") or []
    if not history:
        return JSONResponse({"error": "nothing to revert — no previous channel SEO was recorded"}, status_code=404)
    previous = history[-1]["previous"]
    try:
        from upload import get_youtube_service
        yt = await asyncio.to_thread(get_youtube_service)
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
        _channel_seo_save(saved)
        await _core._broadcast({"type": "log", "level": "INFO",
                                "text": "↩️ Channel SEO reverted — previous description + keywords restored"})
        return JSONResponse({"ok": True})
    except Exception as exc:
        _core.logger.error(f"Channel SEO revert error: {exc}")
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
