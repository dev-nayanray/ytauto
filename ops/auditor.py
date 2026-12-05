"""
Auditor: scorecards for every video and every channel, plus trend opportunities.

Video scorecard (0-100) — five areas, each scored from data the system already has:
  seo           title length/shape, description depth, tags and hashtags within YouTube limits
  thumbnail     present, 16:9, >= 1280x720, under YouTube's 2 MB limit, not too dark/flat;
                optional Claude vision review (costs a few cents, off by default)
  quality       the Quality Gate's last verdict and score (main pipeline)
  policy        content_policy.check_text on the title + description
  originality   similarity of the title/tags/description to the channel's other videos —
                YouTube's inauthentic-content policy demonetizes mass-produced, repetitive uploads
  performance   (published videos with synced stats) views vs the pipeline's median

Channel scorecard — upload consistency, backlog, review queue, YPP progress,
average video score, the most common issues, goals.
"""
from __future__ import annotations

import logging
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ops import inventory
from ops.tools import register

logger = logging.getLogger(__name__)

ROLE_PIPELINES = {"main": ("main", "tutorial"), "meditation": ("meditation",)}
WEIGHTS = {"seo": 0.25, "thumbnail": 0.2, "quality": 0.15, "policy": 0.15, "originality": 0.15, "performance": 0.10}

_WORD = re.compile(r"[a-z0-9ঀ-৿]+")
_STOP = {"the", "a", "an", "to", "of", "and", "for", "in", "on", "with", "how", "your", "you", "i", "is",
         "this", "that", "it", "my", "by", "at", "from", "or", "be", "are", "use", "using", "2025", "2026",
         "minutes", "minute", "hour", "hours", "music", "video"}


def _issue(area: str, severity: str, text: str, fix: str = "") -> dict:
    return {"area": area, "severity": severity, "issue": text, **({"fix": fix} if fix else {})}


def _tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP and len(w) > 1}


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


# ── Area checks ────────────────────────────────────────────────────────────────

def check_seo(item: dict, seo: dict) -> tuple[float, list[dict]]:
    issues: list[dict] = []
    if not seo:
        return 0.0, [_issue("seo", "high", "No SEO metadata (seo.json) yet", "Finish the pipeline's SEO stage")]
    score = 100.0
    title = (seo.get("title") or "").strip()
    n = len(title)
    if n == 0:
        score -= 40
        issues.append(_issue("seo", "high", "Missing title"))
    elif n > 100:
        score -= 30
        issues.append(_issue("seo", "high", f"Title is {n} chars — YouTube rejects titles over 100", "Shorten it"))
    elif n > 70:
        score -= 10
        issues.append(_issue("seo", "low", f"Title is {n} chars — it gets cut off in search (~60-70 shown)",
                             "Put the hook in the first 60 characters"))
    elif n < 25:
        score -= 10
        issues.append(_issue("seo", "medium", f"Title is short ({n} chars) — little room for search words",
                             "Add the main keyword and a reason to click"))
    letters = [c for c in title if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.6 and len(letters) > 12:
        score -= 10
        issues.append(_issue("seo", "medium", "Title is mostly CAPITALS — reads as clickbait", "Use title case"))
    desc = seo.get("description") or ""
    if len(desc) < 120:
        score -= 20
        issues.append(_issue("seo", "medium", f"Description is thin ({len(desc)} chars)",
                             "Write 2-3 paragraphs with the keyword in the first 2 lines"))
    elif len(desc) > 5000:
        score -= 20
        issues.append(_issue("seo", "high", "Description is over YouTube's 5,000-char limit"))
    tags = [str(t) for t in (seo.get("tags") or [])]
    # YouTube counts quotes around multi-word tags plus commas (same rule as upload.sanitize_metadata).
    tag_chars = sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)
    if not tags:
        score -= 10
        issues.append(_issue("seo", "low", "No tags"))
    elif tag_chars > 500:
        score -= 5
        issues.append(_issue("seo", "low", f"Tags total {tag_chars} chars (limit 500) — the uploader drops "
                                           "the tags past the limit, so the last ones are never used",
                             "Put the most important tags first"))
    hashtags = seo.get("hashtags") or []
    if len(hashtags) > 15:
        score -= 15
        issues.append(_issue("seo", "medium", f"{len(hashtags)} hashtags — YouTube ignores all of them above 15",
                             "Keep 3-5 relevant hashtags"))
    if title and tags:
        ttl = _tokens(title)
        if ttl and not any(_tokens(t) & ttl for t in tags[:10]):
            score -= 5
            issues.append(_issue("seo", "low", "Top tags don't share any word with the title",
                                 "Lead the tags with the title's main keyword"))
    return max(0.0, score), issues


def check_thumbnail(item: dict) -> tuple[float, list[dict], dict]:
    path = item.get("thumbnail_path")
    if not path:
        return 0.0, [_issue("thumbnail", "high", "No thumbnail", "Generate one before publishing")], {}
    p = Path(path)
    info: dict[str, Any] = {"bytes": p.stat().st_size if p.exists() else 0}
    issues: list[dict] = []
    score = 100.0
    if info["bytes"] > 2 * 1024 * 1024:
        score -= 40
        issues.append(_issue("thumbnail", "high", "Thumbnail is over YouTube's 2 MB limit", "Re-save as JPEG ~85%"))
    try:
        from PIL import Image, ImageStat
        with Image.open(p) as im:
            w, h = im.size
            info.update(width=w, height=h)
            if w < 1280 or h < 720:
                score -= 25
                issues.append(_issue("thumbnail", "medium", f"Thumbnail is {w}x{h} — YouTube recommends 1280x720"))
            if h and abs(w / h - 16 / 9) > 0.05:
                score -= 20
                issues.append(_issue("thumbnail", "medium", f"Aspect ratio {w}:{h} is not 16:9 — it will be letterboxed"))
            gray = im.convert("L").resize((160, 90))
            st = ImageStat.Stat(gray)
            bright, contrast = st.mean[0], st.stddev[0]
            info.update(brightness=round(bright, 1), contrast=round(contrast, 1))
            if bright < 45:
                score -= 15
                issues.append(_issue("thumbnail", "medium", "Thumbnail is very dark — hard to read on phones",
                                     "Lift the exposure on the subject/text"))
            if contrast < 30:
                score -= 15
                issues.append(_issue("thumbnail", "medium", "Thumbnail has low contrast — looks flat in the feed",
                                     "Increase contrast or add a bold text panel"))
    except Exception as exc:
        score -= 30
        issues.append(_issue("thumbnail", "medium", f"Thumbnail could not be read ({type(exc).__name__})"))
    return max(0.0, score), issues, info


def vision_review(item: dict) -> Optional[dict]:
    """Ask Claude to look at the thumbnail with the title (structured output). Costs a few cents."""
    path = item.get("thumbnail_path")
    if not path:
        return None
    import base64
    import io
    import anthropic
    import config
    from PIL import Image
    if not config.ANTHROPIC_API_KEY:
        return None
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((1280, 720))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
    schema = {"type": "object", "additionalProperties": False,
              "required": ["score", "readable_on_phone", "matches_title", "strengths", "problems", "suggestion"],
              "properties": {"score": {"type": "integer", "description": "0-100 click appeal"},
                             "readable_on_phone": {"type": "boolean"},
                             "matches_title": {"type": "boolean"},
                             "strengths": {"type": "array", "items": {"type": "string"}},
                             "problems": {"type": "array", "items": {"type": "string"}},
                             "suggestion": {"type": "string"}}}
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    resp = client.beta.messages.create(
        model="claude-opus-5-5", max_tokens=2000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.standard_b64encode(buf.getvalue()).decode()}},
            {"type": "text", "text": f"YouTube thumbnail for the video titled: {item.get('title')!r} "
                                     f"({item.get('pipeline')} channel). Judge it as a YouTube growth expert: "
                                     "would it earn clicks in a phone feed next to competitors? Be specific."}]}])
    try:
        from cost_tracker import log_usage
        log_usage("ops_thumbnail_review", resp.model, resp.usage.input_tokens, resp.usage.output_tokens,
                  slug=item.get("slug", ""))
    except Exception:
        pass
    if resp.stop_reason != "end_turn":
        return None
    import json
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    try:
        return json.loads(text)
    except ValueError:
        return None


def check_quality(item: dict) -> tuple[Optional[float], list[dict]]:
    if item["pipeline"] != "main":
        return None, []
    try:
        import db
        hist = db.get_gate_history(item["slug"], limit=1)
    except Exception:
        hist = []
    if not hist:
        if item.get("held_quality_score") is not None:
            return float(item["held_quality_score"]), [_issue("quality", "high", "Held by the Quality Gate",
                                                               "; ".join(map(str, item.get("held_reason") or [])))]
        return None, []
    h = hist[0]
    checks = h.get("checks") or {}
    q = checks.get("quality_score") if isinstance(checks, dict) else None
    score = float(q) if isinstance(q, (int, float)) else (85.0 if h.get("passed") else 45.0)
    if not h.get("passed"):
        score = min(score, 40.0)      # a held video must never look like an "A"
    issues = [] if h.get("passed") else [_issue("quality", "high", "Failed the Quality Gate",
                                                 "; ".join(map(str, (checks or {}).get("reasons") or []))[:300])]
    return min(100.0, max(0.0, score)), issues


def check_policy(seo: dict) -> tuple[float, list[dict]]:
    try:
        from content_policy import check_text
        res = check_text(f"{seo.get('title', '')}\n{seo.get('description', '')}")
    except Exception:
        return 100.0, []
    if res.ok:
        return 100.0, []
    return 20.0, [_issue("policy", "high", r, "Rewrite before publishing") for r in res.reasons]


def check_originality(item: dict, seo: dict, peers: list[dict]) -> tuple[float, list[dict], dict]:
    me_title = _tokens(seo.get("title") or item.get("title", ""))
    me_desc = _tokens((seo.get("description") or "")[:1500])
    best = (0.0, None)
    desc_best = 0.0
    for p in peers:
        if p["slug"] == item["slug"]:
            continue
        sim = _jaccard(me_title, _tokens(p.get("title", "")))
        if sim > best[0]:
            best = (sim, p)
        if me_desc and p.get("_desc_tokens"):
            desc_best = max(desc_best, _jaccard(me_desc, p["_desc_tokens"]))
    issues = []
    score = 100.0
    if best[0] >= 0.75:
        score -= 45
        issues.append(_issue("originality", "high",
                             f"Title is almost the same as “{best[1]['title']}” ({best[0]:.0%} overlap)",
                             "Give each video its own angle — repetitive uploads risk demonetization"))
    elif best[0] >= 0.5:
        score -= 20
        issues.append(_issue("originality", "medium",
                             f"Title is similar to “{best[1]['title']}” ({best[0]:.0%} overlap)",
                             "Vary the wording and promise"))
    if desc_best >= 0.8:
        score -= 35
        issues.append(_issue("originality", "high", f"Description is {desc_best:.0%} the same as another video's",
                             "Write a description specific to this video"))
    elif desc_best >= 0.6:
        score -= 15
        issues.append(_issue("originality", "medium", f"Description is {desc_best:.0%} similar to another video's"))
    return max(0.0, score), issues, {"max_title_similarity": round(best[0], 2), "max_desc_similarity": round(desc_best, 2)}


def check_performance(item: dict, peers: list[dict]) -> tuple[Optional[float], list[dict]]:
    if item.get("status") != "published" or item.get("views") is None:
        return None, []
    views = [p["views"] for p in peers if p.get("views") is not None and p["slug"] != item["slug"]]
    if len(views) < 3:
        return None, []
    med = statistics.median(views) or 1
    ratio = (item["views"] or 0) / med
    score = max(0.0, min(100.0, 50 + 25 * (ratio - 1)))
    issues = []
    if ratio < 0.5:
        issues.append(_issue("performance", "medium",
                             f"{item['views']} views — {ratio:.1f}x the {item['pipeline']} median ({int(med)})",
                             "Test a new thumbnail/title for this video"))
    return round(score, 1), issues


# ── Scorecards ─────────────────────────────────────────────────────────────────

def _seo_of(item: dict) -> dict:
    import json
    try:
        return json.loads((Path(item["dir"]) / "seo.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _peers(pipeline: str) -> list[dict]:
    peers = inventory.list_videos(pipeline, "all", 500)
    for p in peers:
        if p.get("has_seo"):
            p["_desc_tokens"] = _tokens((_seo_of(p).get("description") or "")[:1500])
    return peers


def grade(score: float) -> str:
    return "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else "D" if score >= 40 else "F"


def video_scorecard(slug: str, vision: bool = False, peers: Optional[list[dict]] = None) -> dict:
    item = inventory.find(slug)
    if not item:
        return {"error": f"no video {slug!r}"}
    seo = _seo_of(item)
    peers = peers if peers is not None else _peers(item["pipeline"])
    areas: dict[str, Optional[float]] = {}
    issues: list[dict] = []
    areas["seo"], iss = check_seo(item, seo)
    issues += iss
    areas["thumbnail"], iss, thumb_info = check_thumbnail(item)
    issues += iss
    areas["quality"], iss = check_quality(item)
    issues += iss
    areas["policy"], iss = check_policy(seo)
    issues += iss
    areas["originality"], iss, orig = check_originality(item, seo, peers)
    issues += iss
    areas["performance"], iss = check_performance(item, peers)
    issues += iss
    vision_out = None
    if vision:
        try:
            vision_out = vision_review(item)
        except Exception as exc:
            vision_out = {"error": f"{type(exc).__name__}: {exc}"}
        if vision_out and isinstance(vision_out.get("score"), (int, float)) and areas["thumbnail"]:
            areas["thumbnail"] = round(0.5 * areas["thumbnail"] + 0.5 * float(vision_out["score"]), 1)
            for prob in vision_out.get("problems", [])[:3]:
                issues.append(_issue("thumbnail", "medium", prob, vision_out.get("suggestion", "")))
    used = {k: v for k, v in areas.items() if v is not None}
    wsum = sum(WEIGHTS[k] for k in used)
    overall = round(sum(WEIGHTS[k] * v for k, v in used.items()) / wsum, 1) if wsum else 0.0
    order = {"high": 0, "medium": 1, "low": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 3))
    return {"slug": slug, "pipeline": item["pipeline"], "title": item["title"], "status": item["status"],
            "score": overall, "grade": grade(overall),
            "areas": {k: (round(v, 1) if v is not None else None) for k, v in areas.items()},
            "issues": issues, "thumbnail": thumb_info, "originality": orig,
            **({"vision": vision_out} if vision else {}),
            "views": item.get("views"), "video_id": item.get("video_id")}


def audit_recent(pipeline: str = "all", limit: int = 15) -> dict:
    vids = [v for v in inventory.list_videos(pipeline, "all", 500) if v.get("has_video") or v.get("has_seo")]
    peer_cache: dict[str, list[dict]] = {}
    cards = []
    for v in vids[:limit]:
        peers = peer_cache.setdefault(v["pipeline"], _peers(v["pipeline"]))
        c = video_scorecard(v["slug"], peers=peers)
        cards.append({k: c.get(k) for k in ("slug", "pipeline", "title", "status", "score", "grade", "areas")}
                     | {"top_issues": c.get("issues", [])[:3]})
    avg = round(statistics.mean(c["score"] for c in cards), 1) if cards else None
    counts: dict[str, int] = {}
    for c in cards:
        for i in c["top_issues"]:
            counts[i["area"]] = counts.get(i["area"], 0) + 1
    return {"count": len(cards), "average_score": avg, "issue_areas": counts,
            "worst": sorted(cards, key=lambda c: c["score"])[:5], "videos": cards}


def _role_of(channel: str) -> tuple[str, Optional[str]]:
    """(role, channel id) for a role name or channel id."""
    import channels
    ch = (channel or "main").strip()
    if ch in ROLE_PIPELINES:
        return ch, channels.resolve(ch)
    roles = channels.roles_of(ch)
    return (roles[0] if roles else ""), ch


def _upload_dates(items: list[dict]) -> list[datetime]:
    out = []
    for v in items:
        if v["status"] not in ("published", "scheduled"):
            continue
        raw = v.get("publish_at") or v.get("created_at")
        try:
            out.append(datetime.fromisoformat(str(raw).replace("Z", "+00:00")))
        except ValueError:
            continue
    return sorted(out)


def channel_scorecard(channel: str = "main") -> dict:
    import channels
    role, cid = _role_of(channel)
    pipelines = ROLE_PIPELINES.get(role, ())
    items = [v for p in pipelines for v in inventory.list_videos(p, "all", 1000)]
    out: dict[str, Any] = {"channel": channel, "role": role or None, "channel_id": cid,
                           "title": channels.channel_title(cid or channel) if (cid or channel) else None,
                           "pipelines": list(pipelines)}
    live = None
    try:
        ov = channels.overview()
        live_row = next((c for c in ov.get("channels", []) if c["id"] == cid), None)
        if live_row:
            live = live_row.get("live")
            out["connection_problem"] = live_row.get("error")
    except Exception as exc:
        out["connection_problem"] = str(exc)[:200]
    if live:
        out["subscribers"], out["total_views"], out["youtube_videos"] = live["subscribers"], live["views"], live["videos"]
    now = datetime.now(timezone.utc)
    all_dates = _upload_dates(items)
    dates = [d for d in all_dates if d <= now]
    upcoming = [d for d in all_dates if d > now]
    out["next_scheduled_upload"] = upcoming[0].isoformat(timespec="minutes") if upcoming else None
    last30 = [d for d in dates if d >= now - timedelta(days=30)]
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    out["uploads_last_30_days"] = len(last30)
    out["days_since_last_upload"] = (now - dates[-1]).days if dates else None
    out["longest_gap_days"] = max(gaps) if gaps else None
    out["backlog_ready"] = sum(1 for v in items if v["status"] in ("ready", "assembled"))
    out["held_for_review"] = sum(1 for v in items if v["status"] == "held")
    out["scheduled"] = sum(1 for v in items if v["status"] == "scheduled")
    out["rejected"] = sum(1 for v in items if v["status"] == "rejected")
    try:
        from web import core as _core
        ca = _core._channel_analytics_cache.get(cid or "") or {}
        ypp = ca.get("ypp") or {}
        if ypp:
            out["ypp"] = {**ypp, "note": "watch hours here are the last 28 days; YPP counts 12 months"}
    except Exception:
        pass
    if "ypp" not in out and live:
        out["ypp"] = {"subscribers": live["subscribers"],
                      "subscribers_pct": min(100.0, round(live["subscribers"] / 10, 1)),
                      "watch_hours": None, "note": "refresh analytics for watch hours"}
    recent = audit_recent(pipelines[0], 10) if len(pipelines) == 1 else _merge_audits(pipelines)
    out["video_quality"] = {"average_score": recent["average_score"], "issue_areas": recent["issue_areas"],
                            "worst": [{k: w[k] for k in ("slug", "title", "score", "grade")} for w in recent["worst"][:3]]}
    recs = []
    if (out["days_since_last_upload"] is None or out["days_since_last_upload"] > 7) and not upcoming:
        recs.append("Upload more regularly — no new public video in over a week and nothing scheduled.")
    if out["uploads_last_30_days"] < 8:
        recs.append(f"Only {out['uploads_last_30_days']} upload(s) in 30 days — 2-3 a week builds momentum faster.")
    if out["backlog_ready"]:
        recs.append(f"{out['backlog_ready']} finished video(s) are waiting — review and schedule them.")
    if out["held_for_review"]:
        recs.append(f"{out['held_for_review']} video(s) are held by the Quality Gate — approve or reject them.")
    if recent["issue_areas"]:
        top = max(recent["issue_areas"], key=recent["issue_areas"].get)
        recs.append(f"Most common weakness in recent videos: {top}.")
    out["recommendations"] = recs
    try:
        import goals
        out["goals"] = goals.get_summary(cid or None)
    except Exception:
        pass
    score = 100.0
    gap = out["days_since_last_upload"]
    if not upcoming and (gap is None or gap > 14):
        score -= 30
    elif not upcoming and gap > 7:
        score -= 15
    score -= max(0, 8 - out["uploads_last_30_days"]) * 4   # cadence: ~2 uploads/week is the bar
    if out.get("connection_problem"):
        score -= 20
    vq = recent["average_score"]
    if vq is not None:
        score = 0.6 * score + 0.4 * vq
    out["health_score"] = round(max(0.0, score), 1)
    out["grade"] = grade(out["health_score"])
    return out


def _merge_audits(pipelines) -> dict:
    parts = [audit_recent(p, 8) for p in pipelines]
    vids = [v for p in parts for v in p["videos"]]
    counts: dict[str, int] = {}
    for p in parts:
        for k, n in p["issue_areas"].items():
            counts[k] = counts.get(k, 0) + n
    return {"average_score": round(statistics.mean(v["score"] for v in vids), 1) if vids else None,
            "issue_areas": counts, "worst": sorted(vids, key=lambda v: v["score"])[:5], "videos": vids}


def trend_opportunities(channel: str = "main", live: bool = False) -> dict:
    """Ranked content opportunities from every signal the system has."""
    import growth_intelligence as gi
    role, cid = _role_of(channel)
    out: dict[str, Any] = {"channel": channel, "role": role}
    try:
        out["growth"] = gi.summary(cid or channel or None)
    except Exception as exc:
        out["growth_error"] = str(exc)[:200]
    try:
        import agent_memory
        out["proven_topics"] = agent_memory.get_top_topics(8, channel_id=cid)
    except Exception:
        pass
    try:
        import competitor
        sig = competitor.get_actionable_signals(10)
        if cid:
            sig = [s for s in sig if not s.get("owner") or s.get("owner") == cid] or sig
        out["competitor_signals"] = sig[:8]
    except Exception:
        pass
    if role == "main":
        try:
            import keywords_queue
            out["queued_keywords"] = [q["keyword"] for q in keywords_queue.load_queue()[:10]]
        except Exception:
            pass
        if live:
            try:
                import research
                out["live_trending_keywords"] = research.get_trending_keywords(8)
            except Exception as exc:
                out["live_trending_error"] = str(exc)[:200]
    if role == "meditation":
        try:
            from meditation.themes import THEMES
            made: dict[str, int] = {}
            for v in inventory.list_videos("meditation", "all", 1000):
                key = next((k for k in THEMES if f"_{k}_" in v["slug"] or v["slug"].endswith(f"_{k}")), None)
                if key:
                    made[key] = made.get(key, 0) + 1
            out["theme_coverage"] = {k: made.get(k, 0) for k in THEMES}
            out["unused_themes"] = [k for k in THEMES if not made.get(k)]
        except Exception:
            pass
    return out


# ── Tools ──────────────────────────────────────────────────────────────────────

@register("audit_video",
          "Score one video 0-100 across SEO, thumbnail, Quality Gate, policy, originality (repetitive-content "
          "risk) and performance, with concrete issues and fixes. vision=true also has Claude look at the "
          "thumbnail (costs a few cents).", "read",
          {"slug": {"type": "string"}, "vision": {"type": "boolean"}}, ["slug"])
def _t_audit_video(slug: str, vision: bool = False) -> dict:
    return video_scorecard(slug, vision=bool(vision))


@register("audit_recent_videos",
          "Scorecards for the most recent videos of a pipeline (or all): average score, most common weak "
          "areas, and the worst videos.", "read",
          {"pipeline": {"type": "string", "enum": ["all", "main", "meditation", "tutorial"]},
           "limit": {"type": "integer"}})
def _t_audit_recent(pipeline: str = "all", limit: int = 15) -> dict:
    return audit_recent(pipeline or "all", max(1, min(int(limit or 15), 40)))


@register("audit_channel",
          "Channel scorecard: upload consistency, backlog, held videos, YouTube Partner Program progress, "
          "average video quality, goals and recommendations.", "read",
          {"channel": {"type": "string", "description": "main (default), meditation or a channel id"}})
def _t_audit_channel(channel: str = "main") -> dict:
    return channel_scorecard(channel or "main")


@register("trend_opportunities",
          "Ranked content opportunities for a channel from growth intelligence, proven topics, competitor "
          "breakouts, the keyword queue and (meditation) unused themes. live=true also pulls fresh trending "
          "keywords from the web (slower).", "read",
          {"channel": {"type": "string"}, "live": {"type": "boolean"}})
def _t_trends(channel: str = "main", live: bool = False) -> dict:
    return trend_opportunities(channel or "main", bool(live))
