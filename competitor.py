"""
Competitor Intelligence Engine.

Why this exists
----------------
The v2 audit found no competitor-analysis stage anywhere in the pipeline —
research.py scores keywords in isolation, with no visibility into who
actually occupies page one for a given topic, or which nearby channels are
overperforming *their own* normal distribution right now (the strongest
available signal that a topic/format is breaking out).

This module continuously tracks a small, human-curated list of competitor
channels (configured via channel_settings.competitor_channel_ids) and for
each one records:
    latest uploads, views-per-hour, views-per-subscriber, upload frequency,
    video duration, title formula, topic cluster, upload timing.

For the handful of videos that are genuinely overperforming (highest
views-per-hour across all tracked channels), it runs a deeper LLM judgment
pass — including an actual look at the thumbnail image — to answer the
four questions the growth team actually needs answered:
    why is this growing, is it genuinely viral or just a big-channel bump,
    should we make something similar, and is the trend already saturated.

All data is persisted via db.py (competitor_channels / competitor_videos
tables) so the Recommendation/Viral Score Engine can query it directly.
"""
from __future__ import annotations

import base64
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import requests

import db
from config import ANTHROPIC_API_KEY, CHANNEL_NICHE, CLAUDE_MODEL, YOUTUBE_API_KEY

logger = logging.getLogger(__name__)

_MAX_UPLOADS_PER_CHANNEL = 15
_LOOKBACK_DAYS_FOR_FREQUENCY = 30
_DEEP_ANALYSIS_TOP_N = 10   # only the top N by views/hour get the expensive LLM+vision pass


# ── Channel resolution / config ─────────────────────────────────────────────────

def resolve_channel_id(handle_or_url_or_id: str) -> Optional[str]:
    """
    Accepts a raw channel ID (UC...), an @handle, or a full channel/handle URL
    and returns the canonical channel ID, or None if it can't be resolved.
    """
    raw = handle_or_url_or_id.strip()
    if re.fullmatch(r"UC[\w-]{22}", raw):
        return raw

    handle = raw
    m = re.search(r"(?:youtube\.com/)?@([\w.-]+)", raw)
    if m:
        handle = "@" + m.group(1)
    elif not handle.startswith("@"):
        handle = "@" + handle

    if not YOUTUBE_API_KEY:
        logger.warning("YOUTUBE_API_KEY not set — cannot resolve channel handle")
        return None
    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        resp = yt.channels().list(part="id", forHandle=handle).execute()
        items = resp.get("items", [])
        if items:
            return items[0]["id"]
    except Exception as exc:
        logger.warning(f"resolve_channel_id('{handle_or_url_or_id}') failed: {exc}")
    return None


def add_competitor_channel(handle_or_url_or_id: str) -> Optional[dict]:
    """Resolve + register a competitor channel. Returns the channel dict, or None."""
    channel_id = resolve_channel_id(handle_or_url_or_id)
    if not channel_id:
        return None
    meta = refresh_channel_metadata(channel_id)
    return meta


def refresh_channel_metadata(channel_id: str) -> Optional[dict]:
    if not YOUTUBE_API_KEY:
        return None
    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        resp = yt.channels().list(part="snippet,statistics", id=channel_id).execute()
        items = resp.get("items", [])
        if not items:
            return None
        ch = items[0]
        title = ch["snippet"]["title"]
        subs = int(ch.get("statistics", {}).get("subscriberCount", 0))
        db.upsert_competitor_channel(channel_id, title, subs)
        return {"channel_id": channel_id, "title": title, "subscriber_count": subs}
    except Exception as exc:
        logger.warning(f"refresh_channel_metadata({channel_id}) failed: {exc}")
        return None


def _configured_channel_ids() -> list[str]:
    try:
        import channel_settings
        return list(channel_settings.get("competitor_channel_ids", []) or [])
    except Exception:
        return []


# Realistic "aspire to beat" range — excludes near-zero channels (no signal
# to learn from) and mega-channels (MrBeast-scale outliers whose format
# usually isn't reproducible by a small channel, per the audit's guidance
# to filter these out of "aspire to beat" scoring).
_SUGGEST_MIN_SUBS = 5_000
_SUGGEST_MAX_SUBS = 2_000_000


def suggest_channels(seed_topics: Optional[list[str]] = None, max_results: int = 10) -> list[dict]:
    """
    Finds real candidate channels to track, so getting started with the
    Competitor Intelligence Engine doesn't require already knowing 5-10
    channel handles off the top of your head — the engine is otherwise
    fully built but sits idle until *some* channel list exists.

    Searches YouTube for channels matching the configured seed topics
    (falls back to channel_settings.seed_topics, then a niche-derived
    default), filters to a realistic subscriber range, and excludes
    channels already tracked. Returns
    [{channel_id, title, subscriber_count, description}, ...], sorted by
    subscriber count descending — a human still picks which ones to add.
    """
    if not YOUTUBE_API_KEY:
        logger.warning("YOUTUBE_API_KEY not set — cannot suggest channels")
        return []

    if not seed_topics:
        try:
            import channel_settings
            seed_topics = channel_settings.get("seed_topics") or []
        except Exception:
            seed_topics = []
    if not seed_topics:
        seed_topics = [CHANNEL_NICHE]

    already_tracked = set(_configured_channel_ids())
    seen_ids: set[str] = set()
    candidates: list[dict] = []

    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)

        import yt_quota
        for topic in seed_topics[:5]:
            if yt_quota.is_exhausted():
                break
            try:
                resp = yt.search().list(
                    q=topic, part="snippet", type="channel", order="relevance", maxResults=8,
                ).execute()
                yt_quota.record(100)
            except Exception as exc:
                yt_quota.note_error(exc)
                logger.debug(f"suggest_channels search failed for '{topic}': {exc}")
                continue

            channel_ids = [
                item["snippet"]["channelId"] for item in resp.get("items", [])
                if item.get("snippet", {}).get("channelId")
                and item["snippet"]["channelId"] not in seen_ids
                and item["snippet"]["channelId"] not in already_tracked
            ]
            if not channel_ids:
                continue

            stats_resp = yt.channels().list(part="snippet,statistics", id=",".join(channel_ids)).execute()
            for ch in stats_resp.get("items", []):
                cid = ch["id"]
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                subs = int(ch.get("statistics", {}).get("subscriberCount", 0))
                if not (_SUGGEST_MIN_SUBS <= subs <= _SUGGEST_MAX_SUBS):
                    continue
                candidates.append({
                    "channel_id": cid,
                    "title": ch["snippet"]["title"],
                    "subscriber_count": subs,
                    "description": (ch["snippet"].get("description", "") or "")[:160],
                })
    except Exception as exc:
        logger.warning(f"suggest_channels failed: {exc}")
        return candidates

    candidates.sort(key=lambda c: c["subscriber_count"], reverse=True)
    return candidates[:max_results]


# ── Title formula heuristic (cheap, deterministic — no LLM call) ──────────────

_TITLE_FORMULAS: list[tuple[str, re.Pattern]] = [
    ("list_number",   re.compile(r"^\s*\d+\s+\w", re.I)),
    ("how_to",        re.compile(r"\bhow\s+to\b", re.I)),
    ("warning",       re.compile(r"\b(stop|never|warning|danger|mistake|avoid)\b", re.I)),
    ("comparison",    re.compile(r"\bvs\.?\b|\bversus\b|\bor\b.{0,20}\bwhich\b", re.I)),
    ("case_study",    re.compile(r"\bi\s+(tried|tested|built|used|made)\b", re.I)),
    ("question",      re.compile(r"\?\s*$")),
    ("prediction",    re.compile(r"\b(will|future|2026|2027|coming|next)\b", re.I)),
    ("secret_reveal", re.compile(r"\b(secret|nobody|truth|revealed|hidden)\b", re.I)),
    ("controversial", re.compile(r"\b(wrong|lie|scam|fake|dead|over|dying)\b", re.I)),
]


def classify_title_formula(title: str) -> str:
    for name, pattern in _TITLE_FORMULAS:
        if pattern.search(title):
            return name
    return "statement"


# ── Metrics ──────────────────────────────────────────────────────────────────────

def _hours_since(published_at: str) -> float:
    try:
        pub = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - pub
        return max(delta.total_seconds() / 3600.0, 0.1)
    except Exception:
        return 24.0 * 30  # assume a month old if unparsable — de-prioritizes it, doesn't crash


def _parse_iso_duration(dur: str) -> int:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur or "")
    if not m:
        return 0
    h, mnt, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mnt * 60 + s


# ── Fetch latest uploads for one channel ────────────────────────────────────────

def fetch_latest_uploads(channel_id: str, max_results: int = _MAX_UPLOADS_PER_CHANNEL) -> list[dict]:
    """Latest uploads for one channel with views/duration/thumbnail, no LLM cost."""
    import yt_quota
    if not YOUTUBE_API_KEY or yt_quota.is_exhausted():
        return []
    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)
        # The channel's "uploads" playlist (UC… -> UU…) lists its videos
        # newest-first for 1 quota unit, vs 100 units for search.list —
        # the scan used to exhaust the daily quota on its own.
        uploads_playlist = "UU" + channel_id[2:] if channel_id.startswith("UC") else None
        if uploads_playlist is None:
            ch = yt.channels().list(part="contentDetails", id=channel_id).execute()
            yt_quota.record(1)
            items = ch.get("items", [])
            if not items:
                return []
            uploads_playlist = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        pl_resp = yt.playlistItems().list(
            playlistId=uploads_playlist, part="contentDetails", maxResults=max_results,
        ).execute()
        yt_quota.record(1)
        vid_ids = [i["contentDetails"]["videoId"] for i in pl_resp.get("items", [])
                   if i.get("contentDetails", {}).get("videoId")]
        if not vid_ids:
            return []
        stats_resp = yt.videos().list(
            part="snippet,statistics,contentDetails", id=",".join(vid_ids)
        ).execute()
        yt_quota.record(1)
        out = []
        for item in stats_resp.get("items", []):
            snip = item["snippet"]
            stats = item.get("statistics", {})
            views = int(stats.get("viewCount", 0))
            published_at = snip.get("publishedAt", "")
            hours = _hours_since(published_at)
            out.append({
                "video_id":     item["id"],
                "title":        snip.get("title", ""),
                "published_at": published_at,
                "duration_s":   _parse_iso_duration(item.get("contentDetails", {}).get("duration", "")),
                "views":        views,
                "likes":        int(stats.get("likeCount", 0)),
                "comments":     int(stats.get("commentCount", 0)),
                "thumbnail_url": (snip.get("thumbnails", {}).get("high", {})
                                   .get("url") or snip.get("thumbnails", {}).get("default", {}).get("url", "")),
                "views_per_hour": round(views / hours, 2),
                "title_formula": classify_title_formula(snip.get("title", "")),
            })
        return out
    except Exception as exc:
        yt_quota.note_error(exc)
        logger.warning(f"fetch_latest_uploads({channel_id}) failed: {exc}")
        return []


def compute_upload_frequency(uploads: list[dict]) -> Optional[float]:
    """Uploads per week, based on the fetched window."""
    if len(uploads) < 2:
        return None
    dates = sorted(u["published_at"] for u in uploads if u.get("published_at"))
    if len(dates) < 2:
        return None
    try:
        first = datetime.fromisoformat(dates[0].replace("Z", "+00:00"))
        last = datetime.fromisoformat(dates[-1].replace("Z", "+00:00"))
        span_days = max((last - first).total_seconds() / 86400, 1.0)
        return round(len(dates) / span_days * 7, 2)
    except Exception:
        return None


# ── Deep LLM+vision judgment (only for standout videos) ────────────────────────

def _download_image_b64(url: str) -> Optional[tuple[str, str]]:
    try:
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        media_type = resp.headers.get("Content-Type", "image/jpeg").split(";")[0]
        return base64.b64encode(resp.content).decode("ascii"), media_type
    except Exception as exc:
        logger.debug(f"thumbnail download failed for {url}: {exc}")
        return None


def owner_of(competitor_id: str) -> str | None:
    """Which of my channels this competitor is tracked for (default: the main pipeline's channel)."""
    try:
        import channel_settings
        import channels
        own = (channel_settings.get("competitor_owner", {}) or {}).get(competitor_id)
        return own or channels.resolve("main")
    except Exception:
        return None


def owner_niche(competitor_id: str) -> str:
    try:
        import channels
        own = owner_of(competitor_id)
        if own and channels.known(own):
            prof = channels.load_profile(own)
            return ", ".join(x for x in (prof.get("niche"), prof.get("audience")) if x)
    except Exception:
        pass
    return ""


def analyze_video_with_llm(video: dict, channel: dict) -> dict:
    """
    Deep judgment pass for a single standout video: why is it growing, is it
    genuinely viral, should this channel make something similar, and is the
    trend already saturated. Includes the actual thumbnail image when it can
    be downloaded, so "thumbnail style" is a real visual read, not a guess
    from the title alone.
    """
    if not ANTHROPIC_API_KEY:
        return {}
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

        content: list[dict] = []
        img = _download_image_b64(video.get("thumbnail_url", ""))
        if img:
            data, media_type = img
            content.append({
                "type": "image",
                "source": {"type": "base64", "media_type": media_type, "data": data},
            })

        niche = owner_niche(video.get("channel_id") or channel.get("channel_id", "")) or CHANNEL_NICHE
        prompt = f"""You are a YouTube competitive-intelligence analyst for a channel in: {niche}

A competitor video is overperforming. Here is what we know:
  Channel: {channel.get('title', 'unknown')} ({channel.get('subscriber_count', 0):,} subscribers)
  Title: "{video.get('title', '')}"
  Views: {video.get('views', 0):,}
  Views per hour since publish: {video.get('views_per_hour', 0):,.1f}
  Views per subscriber: {video.get('views_per_sub', 0):.3f}
  Duration: {video.get('duration_s', 0)}s
  Title formula detected: {video.get('title_formula', 'unknown')}
  {"The thumbnail image is attached above." if img else "(thumbnail image unavailable — judge from title/metrics only)"}

Answer as strict JSON, no markdown, no explanation outside the JSON:
{{
  "why_growing": "<1-2 sentence causal explanation, specific not generic>",
  "is_genuinely_viral": true/false,
  "viral_reason": "<why this crossed from 'channel-normal' into 'breakout', or why it's just a big-channel baseline bump>",
  "should_replicate": true/false,
  "replicate_reasoning": "<specific — what angle to take, not 'make a similar video'>",
  "saturation_risk": "low"|"medium"|"high",
  "topic_cluster": "<2-4 word topic bucket>",
  "hook_style": "<curiosity|shock|question|story|statistic|myth|mistake|challenge|comparison|prediction|urgency>",
  "thumbnail_style_description": "<what's visually in the thumbnail: subject, expression, color, composition>"
}}"""
        content.append({"type": "text", "text": prompt})

        message = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=600,
            messages=[{"role": "user", "content": content}],
        )
        try:
            from cost_tracker import log_usage, record_anthropic_success
            log_usage("competitor_analysis", CLAUDE_MODEL,
                      message.usage.input_tokens, message.usage.output_tokens)
            record_anthropic_success()
        except Exception:
            pass

        raw = message.content[0].text.strip()
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            return {}
        import json
        return json.loads(m.group())
    except Exception as exc:
        logger.warning(f"analyze_video_with_llm failed for {video.get('video_id')}: {exc}")
        try:
            from cost_tracker import record_anthropic_failure
            record_anthropic_failure(exc)
        except Exception:
            pass
        return {}


# ── Orchestration ────────────────────────────────────────────────────────────────

def run_competitor_scan(channel_ids: Optional[list[str]] = None,
                         deep_analysis_top_n: int = _DEEP_ANALYSIS_TOP_N) -> dict:
    """
    Full scan cycle: refresh every configured competitor channel's latest
    uploads and metrics (cheap, Data-API-only), then run the deep LLM+vision
    judgment pass only on the globally top-N videos by views-per-hour (the
    "is this actually breaking out" signal), to keep API cost proportional
    to how interesting a video actually is rather than linear in channel count.
    """
    ids = channel_ids or _configured_channel_ids()
    if not ids:
        logger.info("Competitor scan: no channels configured (channel_settings.competitor_channel_ids)")
        return {"channels_checked": 0, "videos_seen": 0, "top_videos": []}

    all_videos: list[dict] = []
    channels_checked = 0
    for channel_id in ids:
        meta = refresh_channel_metadata(channel_id)
        if not meta:
            continue
        channels_checked += 1
        uploads = fetch_latest_uploads(channel_id)
        freq = compute_upload_frequency(uploads)
        for v in uploads:
            v["channel_id"] = channel_id
            v["channel_title"] = meta["title"]
            v["views_per_sub"] = round(v["views"] / max(meta["subscriber_count"], 1), 4)
            db.upsert_competitor_video(
                v["video_id"], channel_id=channel_id, title=v["title"],
                published_at=v["published_at"], duration_s=v["duration_s"],
                views=v["views"], likes=v["likes"], comments=v["comments"],
                views_per_hour=v["views_per_hour"], views_per_sub=v["views_per_sub"],
                thumbnail_url=v["thumbnail_url"],
            )
            all_videos.append(v)
        logger.info(
            f"Competitor scan: {meta['title']} — {len(uploads)} uploads, "
            f"~{freq or 0:.1f}/week"
        )

    all_videos.sort(key=lambda v: v["views_per_hour"], reverse=True)
    top_candidates = all_videos[:deep_analysis_top_n]

    analyzed: list[dict] = []
    try:
        from cost_tracker import is_anthropic_known_exhausted
    except Exception:
        is_anthropic_known_exhausted = lambda: False  # noqa: E731

    if top_candidates and is_anthropic_known_exhausted():
        logger.warning(
            f"Skipping deep analysis for {len(top_candidates)} candidate(s) — "
            f"Anthropic API is known to be unusable (credit/billing). Not "
            f"wasting calls that are known to fail; will retry once it recovers."
        )
    else:
        for v in top_candidates:
            channel_meta = {"title": v["channel_title"],
                             "subscriber_count": round(v["views"] / max(v["views_per_sub"], 0.0001))}
            analysis = analyze_video_with_llm(v, channel_meta)
            if analysis:
                db.upsert_competitor_video(
                    v["video_id"],
                    topic_cluster=analysis.get("topic_cluster", ""),
                    analysis=analysis,
                )
                analyzed.append({**v, "analysis": analysis})
            elif is_anthropic_known_exhausted():
                # The failure that just happened was account-level (not a
                # one-off) — stop burning through the rest of this batch
                # instead of repeating the same doomed call 9 more times.
                logger.warning(
                    f"Stopping deep analysis early — {len(analyzed)}/{len(top_candidates)} "
                    f"done before hitting a credit/billing failure."
                )
                break

    logger.info(
        f"Competitor scan complete: {channels_checked} channels, "
        f"{len(all_videos)} videos, {len(analyzed)} deep-analyzed"
    )
    return {
        "channels_checked": channels_checked,
        "videos_seen": len(all_videos),
        "top_videos": analyzed,
    }


def get_actionable_signals(limit: int = 10) -> list[dict]:
    """
    Overperforming competitor videos worth acting on: analyzed, flagged
    should_replicate, and not already saturated. Feeds the Recommendation
    Engine as weighted topic candidates.
    """
    rows = db.get_top_competitor_videos(limit=limit * 3)
    out = []
    for r in rows:
        analysis = r.get("analysis") or {}
        if analysis.get("should_replicate") and analysis.get("saturation_risk") != "high":
            out.append(r)
        if len(out) >= limit:
            break
    return out
