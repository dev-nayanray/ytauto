"""
Agent learning memory for ytauto.

Records per-video performance after each YouTube stats refresh.
Derives actionable insights: best topics, best upload times, best script length.
These insights feed back into research.py keyword ranking and upload scheduling.
"""
import json
import logging

from jsonio import atomic_write_text as _atomic_write_text
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_BASE       = Path(__file__).parent
MEMORY_FILE = _BASE / "agent_memory.json"


# ── Persistence (multi-channel scoped) ────────────────────────────────────────

_EMPTY_MEMORY = {"videos": {}, "topic_scores": {}, "insights": {}, "updated_at": ""}


def _memory_key(channel_id: str | None = None) -> str:
    """
    Map *channel_id* to its state_store key:
      - None / '' / 'main' / main pipeline's channel id -> 'agent_memory' (backwards compatible)
      - Any other channel id (e.g. meditation or extra connected channel) -> 'agent_memory:<cid>'
    """
    if not channel_id:
        return "agent_memory"
    cid = str(channel_id).strip()
    if not cid or cid == "main":
        return "agent_memory"
    try:
        import channels
        resolved = channels.resolve(cid) or cid
        main_id = channels.resolve("main")
        if resolved == "main" or (main_id and resolved == main_id):
            return "agent_memory"
        return f"agent_memory:{resolved}"
    except Exception:
        return f"agent_memory:{cid}"


def _load(channel_id: str | None = None) -> dict:
    import state_store
    key = _memory_key(channel_id)
    legacy = MEMORY_FILE if key == "agent_memory" else None
    fresh = {"videos": {}, "topic_scores": {}, "insights": {}, "updated_at": ""}
    return state_store.load(key, fresh, legacy=legacy)


def _save(mem: dict, channel_id: str | None = None) -> None:
    import state_store
    mem["updated_at"] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    state_store.save(_memory_key(channel_id), mem)


# ── Recording ─────────────────────────────────────────────────────────────────

def record_video(
    slug: str,
    keyword: str,
    views: int,
    likes: int,
    comments: int,
    duration_s: int,
    upload_date: str,   # "YYYY-MM-DD"
    script_words: int = 0,
    thumbnail_style: int = -1,
    # ── v3 additions — all optional, all default to "unknown" so every
    # existing caller (dashboard.py's old Data-API-only path, tests, etc.)
    # keeps working with zero changes. These close the CTR/retention gap
    # identified in the v2 audit: v1/v2 never captured the two metrics that
    # actually explain distribution (impressions/CTR) and stickiness
    # (retention) — record_video() had no fields for them at all.
    ctr: float | None = None,
    impressions: int | None = None,
    avg_view_duration_s: float | None = None,
    avg_percentage_viewed: float | None = None,
    retention_curve: list | None = None,
    traffic_sources: dict | None = None,
    subscribers_gained: int | None = None,
    shares: int | None = None,
    returning_viewers_pct: float | None = None,
    channel_id: str | None = None,
) -> None:
    """Record or update performance data for one video (scoped to *channel_id*)."""
    mem = _load(channel_id)
    videos: dict = mem.setdefault("videos", {})

    entry = videos.get(slug, {})
    entry.update({
        "slug":            slug,
        "keyword":         keyword,
        "views":           views,
        "likes":           likes,
        "comments":        comments,
        "duration_s":      duration_s,
        "upload_date":     upload_date,
        "script_words":    script_words,
        "thumbnail_style": thumbnail_style,
        "engagement_rate": round((likes + comments) / max(views, 1), 4),
        "recorded_at":     datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
    })
    if channel_id:
        entry["channel_id"] = channel_id

    # ── v3 analytics fields — only overwrite when a real value is supplied,
    # so a Data-API-only refresh never wipes out analytics captured earlier
    # in the same day by a fuller sync.
    for key, val in (
        ("ctr", ctr), ("impressions", impressions),
        ("avg_view_duration_s", avg_view_duration_s),
        ("avg_percentage_viewed", avg_percentage_viewed),
        ("retention_curve", retention_curve),
        ("traffic_sources", traffic_sources),
        ("subscribers_gained", subscribers_gained),
        ("shares", shares),
        ("returning_viewers_pct", returning_viewers_pct),
    ):
        if val is not None:
            entry[key] = val

    # Upload hour/day (best-effort from upload_date)
    try:
        dt = datetime.fromisoformat(upload_date)
        entry["upload_hour"] = dt.hour
        entry["upload_day"]  = dt.strftime("%A")
    except Exception:
        pass

    videos[slug] = entry
    mem["videos"] = videos

    # Recompute derived insights after each recording
    mem["topic_scores"] = _compute_topic_scores(videos)
    mem["insights"]     = _compute_insights(videos)
    _save(mem, channel_id)

    # Mirror into the SQLite layer so scoring/gate/competitor agents that
    # query `db` see the same numbers. Best-effort: the JSON file above is
    # still the source of truth for this module's own reads, so a DB error
    # here must never block recording.
    try:
        import db as _db
        _db.upsert_video(
            slug, keyword=keyword, views=views, likes=likes, comments=comments,
            ctr=ctr, impressions=impressions,
            avg_view_duration_s=avg_view_duration_s,
            avg_percentage_viewed=avg_percentage_viewed,
            retention_curve=retention_curve, traffic_sources=traffic_sources,
            subscribers_gained=subscribers_gained, shares=shares,
            returning_viewers_pct=returning_viewers_pct,
        )
    except Exception as exc:
        logger.debug(f"db mirror skipped for {slug}: {exc}")


def record_batch(video_stats: list[dict], channel_id: str | None = None) -> int:
    """
    Batch-record from YouTube API results for *channel_id*.
    Returns number of videos recorded.
    """
    count = 0
    for v in video_stats:
        try:
            slug = v.get("slug", "")
            if not slug:
                continue
            record_video(
                slug=slug,
                keyword=v.get("keyword", slug.replace("_", " ")),
                views=int(v.get("views", 0)),
                likes=int(v.get("likes", 0)),
                comments=int(v.get("comments", 0)),
                duration_s=int(v.get("duration_s", 0)),
                upload_date=v.get("upload_date") or v.get("published_at", "")[:10],
                script_words=v.get("script_words", 0),
                ctr=v.get("ctr"),
                impressions=v.get("impressions"),
                avg_view_duration_s=v.get("avg_view_duration_s"),
                avg_percentage_viewed=v.get("avg_percentage_viewed"),
                retention_curve=v.get("retention_curve"),
                traffic_sources=v.get("traffic_sources"),
                subscribers_gained=v.get("subscribers_gained"),
                shares=v.get("shares"),
                returning_viewers_pct=v.get("returning_viewers_pct"),
                channel_id=v.get("channel_id") or channel_id,
            )
            count += 1
        except Exception as exc:
            logger.debug(f"record_batch skip {v.get('slug')}: {exc}")
    return count


# ── Topic scoring ─────────────────────────────────────────────────────────────

def _extract_topics(keyword: str) -> list[str]:
    """Pull meaningful single/double words from a keyword string."""
    kw = keyword.lower()
    words = re.findall(r"\b[a-z]{3,}\b", kw)
    stop  = {"the","and","for","with","how","you","are","this","that","from",
              "your","have","will","can","use","make","best","free","what",
              "into","more","also","about","using","tutorial","beginners",
              "complete","guide","explain","explained","simply","simple",
              "working","actually","honest","truth","results"}
    return [w for w in words if w not in stop][:5]


def _compute_topic_scores(videos: dict) -> dict:
    """Average views per topic word across all recorded videos."""
    topic_views: dict[str, list[int]] = defaultdict(list)
    for v in videos.values():
        kw     = v.get("keyword", "")
        views  = int(v.get("views", 0))
        topics = _extract_topics(kw)
        for t in topics:
            topic_views[t].append(views)

    scores: dict[str, dict] = {}
    for topic, view_list in topic_views.items():
        scores[topic] = {
            "avg_views":   round(sum(view_list) / len(view_list)),
            "max_views":   max(view_list),
            "count":       len(view_list),
            "total_views": sum(view_list),
        }
    return scores


# ── Insights ──────────────────────────────────────────────────────────────────

def _compute_insights(videos: dict) -> dict:
    if not videos:
        return {}

    all_views   = [int(v.get("views", 0)) for v in videos.values()]
    all_likes   = [int(v.get("likes", 0)) for v in videos.values()]
    all_eng     = [float(v.get("engagement_rate", 0)) for v in videos.values()]

    # Best upload day
    day_views: dict[str, list] = defaultdict(list)
    for v in videos.values():
        day = v.get("upload_day")
        if day:
            day_views[day].append(int(v.get("views", 0)))
    best_day = max(day_views, key=lambda d: sum(day_views[d]) / len(day_views[d])) if day_views else None
    best_day_avg = round(sum(day_views[best_day]) / len(day_views[best_day])) if best_day else 0

    # Best script length bracket.
    #
    # Gated behind a minimum sample size per bucket (3) — with few videos,
    # "best" bucket is really "whichever bucket happens to contain the
    # oldest video" (older videos have had more time to accumulate views
    # regardless of actual quality), which previously surfaced as advice to
    # lengthen scripts even after the pipeline was deliberately shortened
    # from a 10-minute to a 6-minute target for retention reasons — the age
    # confound was recommending the opposite of a considered fix. Below the
    # threshold this stays None rather than presenting noise as insight.
    _MIN_BUCKET_SAMPLE = 3
    length_buckets: dict[str, list] = {"short(<800)": [], "medium(800-1400)": [], "long(>1400)": []}
    for v in videos.values():
        w = int(v.get("script_words", 0))
        vw = int(v.get("views", 0))
        if 0 < w < 800:
            length_buckets["short(<800)"].append(vw)
        elif 800 <= w <= 1400:
            length_buckets["medium(800-1400)"].append(vw)
        elif w > 1400:
            length_buckets["long(>1400)"].append(vw)
    best_length = None
    best_length_avg = 0
    for bracket, vlist in length_buckets.items():
        if len(vlist) >= _MIN_BUCKET_SAMPLE:
            avg = sum(vlist) / len(vlist)
            if avg > best_length_avg:
                best_length_avg = avg
                best_length = bracket

    # Top 5 videos
    sorted_vids = sorted(videos.values(), key=lambda v: int(v.get("views", 0)), reverse=True)
    top_videos  = [{"slug": v["slug"], "keyword": v.get("keyword",""), "views": v.get("views",0)} for v in sorted_vids[:5]]

    # ── v3: CTR / retention insights ──────────────────────────────────────────
    # Gated behind a minimum sample size — computing "best upload day" or a
    # CTR average off a handful of videos is noise, not signal, and v1/v2
    # never distinguished the two. `sample_size_reliable` lets callers (the
    # dashboard, the Quality Gate) decide whether to trust these numbers yet.
    MIN_RELIABLE_SAMPLE = 8
    sample_size_reliable = len(videos) >= MIN_RELIABLE_SAMPLE

    ctrs = [float(v["ctr"]) for v in videos.values() if v.get("ctr") is not None]
    pct_viewed = [float(v["avg_percentage_viewed"]) for v in videos.values()
                  if v.get("avg_percentage_viewed") is not None]
    avg_ctr = round(sum(ctrs) / len(ctrs), 4) if ctrs else None
    avg_pct_viewed = round(sum(pct_viewed) / len(pct_viewed), 2) if pct_viewed else None

    # Retention drop-off clustering: bucket each video's steepest drop into a
    # 10%-of-runtime bucket, and report the bucket most videos share — that's
    # the difference between "this topic doesn't hold interest" (drops
    # scattered) and "the script structure has a specific weak point"
    # (drops cluster at the same relative timestamp, e.g. right after a
    # mid-video CTA).
    dropoff_buckets: dict[int, int] = defaultdict(int)
    for v in videos.values():
        curve = v.get("retention_curve")
        if not curve or len(curve) < 3:
            continue
        try:
            from youtube_analytics import analyze_retention_curve
            info = analyze_retention_curve(curve)
            if info:
                bucket = int(info["drop_at_pct"] // 10) * 10
                dropoff_buckets[bucket] += 1
        except Exception:
            continue
    common_dropoff_bucket = (
        max(dropoff_buckets, key=lambda b: dropoff_buckets[b]) if dropoff_buckets else None
    )

    # Traffic-source mix (aggregate share across videos that have data)
    traffic_totals: dict[str, int] = defaultdict(int)
    for v in videos.values():
        for src, cnt in (v.get("traffic_sources") or {}).items():
            traffic_totals[src] += int(cnt)
    traffic_total_sum = sum(traffic_totals.values())
    traffic_mix = (
        {k: round(v / traffic_total_sum * 100, 1) for k, v in traffic_totals.items()}
        if traffic_total_sum else {}
    )

    return {
        "total_videos":     len(videos),
        "avg_views":        round(sum(all_views) / len(all_views)) if all_views else 0,
        "max_views":        max(all_views) if all_views else 0,
        "total_views":      sum(all_views),
        "avg_likes":        round(sum(all_likes) / len(all_likes)) if all_likes else 0,
        "avg_engagement":   round(sum(all_eng) / len(all_eng), 4) if all_eng else 0,
        "best_upload_day":  best_day,
        "best_day_avg_views": best_day_avg,
        "best_script_length": best_length,
        "top_videos":       top_videos,
        "sample_size_reliable": sample_size_reliable,
        "avg_ctr":              avg_ctr,
        "avg_percentage_viewed": avg_pct_viewed,
        "common_dropoff_bucket_pct": common_dropoff_bucket,
        "traffic_source_mix":   traffic_mix,
    }


# ── Public read API ───────────────────────────────────────────────────────────

def get_all(channel_id: str | None = None) -> dict:
    return _load(channel_id)


def get_insights(channel_id: str | None = None) -> dict:
    return _load(channel_id).get("insights", {})


def get_topic_scores(channel_id: str | None = None) -> dict:
    return _load(channel_id).get("topic_scores", {})


def get_top_topics(n: int = 10, min_count: int = 2, channel_id: str | None = None) -> list[dict]:
    """
    Return top N topics sorted by avg views, restricted to topics that
    recur across at least *min_count* distinct videos.
    """
    scores = get_topic_scores(channel_id)
    eligible = {t: s for t, s in scores.items() if s.get("count", 0) >= min_count}
    ranked = sorted(eligible.items(), key=lambda x: x[1]["avg_views"], reverse=True)
    return [{"topic": t, **s} for t, s in ranked[:n]]


def get_recommendations(n: int = 5, channel_id: str | None = None) -> list[dict]:
    """
    Return content recommendations based on learned patterns for *channel_id*.
    Each recommendation has: title, reason, confidence (low/medium/high)
    """
    mem      = _load(channel_id)
    insights = mem.get("insights", {})
    topics   = get_top_topics(20, channel_id=channel_id)
    recs: list[dict] = []

    # Rec: best performing topics to focus on
    if topics:
        top3 = [t["topic"] for t in topics[:3]]
        recs.append({
            "type":       "topic_focus",
            "title":      f"Focus on topics: {', '.join(top3)}",
            "reason":     f"Your top keywords average {topics[0]['avg_views']:,} views",
            "confidence": "high" if topics[0]["avg_views"] > 100 else "medium",
            "action":     f"Add '{top3[0]}' related keywords to your queue",
        })

    # Rec: best upload day
    best_day = insights.get("best_upload_day")
    if best_day:
        avg = insights.get("best_day_avg_views", 0)
        recs.append({
            "type":       "upload_timing",
            "title":      f"Upload on {best_day}s for best initial reach",
            "reason":     f"Your {best_day} uploads average {avg:,} views",
            "confidence": "medium",
            "action":     f"Set scheduler to run on {best_day}",
        })

    # Rec: script length. Cumulative view count is confounded with video
    # age (older videos simply had more time to accumulate views) more than
    # with actual length — flagged explicitly so this is never read as a
    # clean causal signal, and deliberately does NOT suggest raising
    # TARGET_VIDEO_MINUTES, since that was already lowered on purpose for
    # retention reasons independent of this metric.
    best_len = insights.get("best_script_length")
    if best_len:
        recs.append({
            "type":       "script_length",
            "title":      f"Videos in the {best_len} bracket have the most accumulated views",
            "reason":     "Caveat: this is cumulative views, which is confounded with how long ago "
                          "the video was published, not just its length — treat as a loose signal, "
                          "not a reason to lengthen future scripts.",
            "confidence": "low",
            "action":     "Worth rechecking once avg_percentage_viewed has enough samples per bracket "
                          "to compare retention (not raw views) directly.",
        })

    # Rec: low engagement alert
    avg_eng = insights.get("avg_engagement", 0)
    if 0 < avg_eng < 0.02:
        recs.append({
            "type":       "engagement_alert",
            "title":      "Low engagement rate — improve CTAs in scripts",
            "reason":     f"Avg engagement is {avg_eng:.1%} (target: >2%)",
            "confidence": "high",
            "action":     "Add stronger subscribe CTAs and comment questions",
        })

    # Rec: volume boost
    total_vids = insights.get("total_videos", 0)
    if total_vids < 20:
        recs.append({
            "type":       "volume",
            "title":      "Publish more consistently to accelerate growth",
            "reason":     f"You have {total_vids} videos — channels need 30+ to gain algorithmic momentum",
            "confidence": "high",
            "action":     "Increase --count to 2 or 3 per run",
        })

    # ── v3: CTR / retention recommendations — only surfaced once the sample
    # is large enough to be signal rather than noise (see _compute_insights).
    if insights.get("sample_size_reliable"):
        avg_ctr = insights.get("avg_ctr")
        if avg_ctr is not None and avg_ctr < 0.04:
            recs.append({
                "type":       "ctr_alert",
                "title":      "CTR is below a healthy floor — thumbnail/title are underperforming",
                "reason":     f"Average CTR is {avg_ctr:.1%} (healthy floor for this niche is ~4-6%)",
                "confidence": "high",
                "action":     "Route new videos through the Thumbnail/Title engines' N-variant scoring instead of shipping the first draft",
            })

        avg_pct = insights.get("avg_percentage_viewed")
        if avg_pct is not None and avg_pct < 40:
            recs.append({
                "type":       "retention_alert",
                "title":      "Average percentage viewed is low — videos lose viewers before the payoff",
                "reason":     f"Average percentage viewed is {avg_pct:.0f}% (target: 45%+)",
                "confidence": "high",
                "action":     "Shorten target video length and verify visuals are synced to script content, not looping",
            })

        dropoff = insights.get("common_dropoff_bucket_pct")
        if dropoff is not None:
            recs.append({
                "type":       "dropoff_cluster",
                "title":      f"Viewers consistently drop off around the {dropoff}-{dropoff+10}% mark",
                "reason":     "Multiple videos show their steepest retention drop in the same relative window — a structural script issue, not a topic issue",
                "confidence": "medium",
                "action":     "Review script structure at that relative timestamp (e.g. mid-video CTA placement or a slow section) across recent scripts",
            })

    return recs[:n]


def get_keyword_boost(keyword: str) -> float:
    """
    Returns a multiplier (1.0 = neutral, >1.0 = boosted) for a candidate keyword
    based on how similar keywords have performed historically.
    Used by research.py to re-rank candidates.
    """
    topics = _extract_topics(keyword)
    if not topics:
        return 1.0
    scores = get_topic_scores()
    boosts = [scores[t]["avg_views"] for t in topics if t in scores]
    if not boosts:
        return 1.0
    avg_boost = sum(boosts) / len(boosts)
    # Normalize: channel avg views = baseline
    insights = get_insights()
    channel_avg = insights.get("avg_views", 1) or 1
    multiplier = avg_boost / channel_avg
    return round(max(0.5, min(3.0, multiplier)), 2)
