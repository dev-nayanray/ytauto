"""
Per-video YouTube Analytics ingestion.

Why this exists
----------------
v1/v2 only ever recorded views/likes/comments/duration via the free YouTube
Data API (see dashboard.py's old `_agent_learn_task`). That left the Learning
Agent structurally blind to audience retention — the elapsedVideoTimeRatio
curve that shows whether a video holds attention once clicked, and *where*
exactly viewers leave. That requires the YouTube Analytics API
(`youtubeAnalytics` v2) with the `yt-analytics.readonly` OAuth scope, which
upload.py's SCOPES list already requests but nothing previously called.

About impressions / CTR
------------------------
An earlier version of this module also tried to pull `impressions` and
`impressionClickThroughRate` from this same API, on the assumption that it
was a permissions/YPP-eligibility gate. Verified against the live API and
that assumption was wrong: `youtubeAnalytics.reports().query()` returns a
hard 400 ("Unknown identifier (impressions) given in field
parameters.metrics") for every channel, YPP or not — these metrics are
simply not exposed by the public API at all. They exist only inside the
YouTube Studio UI, which has no supported programmatic access. There is no
API-based fix for this; `get_video_impressions()` is kept as a stable no-op
so callers don't need special-casing, and real CTR is approximated
elsewhere in this codebase via the Title AI / Thumbnail AI's own predicted
scores (see quality_gate.predict_ctr) rather than real measured data.

Every other function here degrades gracefully: a failed sub-call returns an
empty result, never raises — so a channel with almost no data yet still
gets everything it *can* have.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Optional

from config import YOUTUBE_TOKEN_FILE

logger = logging.getLogger(__name__)

_CORE_METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
    "subscribersGained,subscribersLost,likes,comments,shares"
)


_SERVICE_CACHE: dict = {"svc": None, "at": 0.0}
_SERVICE_TTL_S = 30 * 60


def _service():
    """Authenticated youtubeAnalytics v2 service (cached ~30 min), or None if not signed in.

    Each video triggers 5 report queries; building the client and
    refreshing the OAuth token for every single query made the learn cycle
    slow and hammered the token endpoint.
    """
    import time
    if _SERVICE_CACHE["svc"] is not None and time.time() - _SERVICE_CACHE["at"] < _SERVICE_TTL_S:
        return _SERVICE_CACHE["svc"]
    svc = _build_service()
    if svc is not None:
        _SERVICE_CACHE.update(svc=svc, at=time.time())
    return svc


def _build_service():
    """Return an authenticated youtubeAnalytics v2 service, or None if not signed in yet."""
    try:
        from upload import SCOPES
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
    except Exception as exc:
        logger.debug(f"youtubeAnalytics client libs unavailable: {exc}")
        return None

    if not YOUTUBE_TOKEN_FILE.exists():
        return None
    try:
        from upload import load_credentials
        creds = load_credentials(YOUTUBE_TOKEN_FILE)        # its own granted scopes; saved when refreshed
        if "https://www.googleapis.com/auth/yt-analytics.readonly" not in (creds.scopes or []):
            logger.info("YouTube Analytics: the main channel's login has no Analytics permission "
                        "(reconnect it with full access on the Account page)")
            return None
        return build("youtubeAnalytics", "v2", credentials=creds)
    except Exception as exc:
        logger.debug(f"youtubeAnalytics auth failed: {exc}")
        return None


def _first_row(resp: dict) -> dict:
    headers = [h["name"] for h in resp.get("columnHeaders", [])]
    rows = resp.get("rows", [])
    if not rows:
        return {}
    return dict(zip(headers, rows[0]))


def _safe_start_date(published_at: str) -> str:
    """
    Analytics API requires startDate <= endDate. A scheduled video's
    publish date is in the future (startDate > today → every query failed),
    so clamp to today; fall back to 2 years back if unparsable.
    """
    fallback = (date.today() - timedelta(days=730)).isoformat()
    try:
        start = date.fromisoformat((published_at or "")[:10])
    except Exception:
        return fallback
    return min(start, date.today()).isoformat()


# ── Individual metric groups (each fails independently) ────────────────────────

def get_video_core_metrics(video_id: str, published_at: str) -> dict:
    """Lifetime views, watch time, avg duration/%, subs gained/lost, likes, comments, shares."""
    ya = _service()
    if ya is None:
        return {}
    try:
        resp = ya.reports().query(
            ids="channel==MINE",
            startDate=_safe_start_date(published_at),
            endDate=date.today().isoformat(),
            metrics=_CORE_METRICS,
            filters=f"video=={video_id}",
        ).execute()
        return _first_row(resp)
    except Exception as exc:
        logger.debug(f"core metrics unavailable for {video_id}: {exc}")
        return {}


def get_video_impressions(video_id: str, published_at: str) -> dict:
    """
    Always returns {}. Kept as a stable no-op function (rather than removed)
    so callers don't need special-casing — see the module docstring's
    "About impressions/CTR" note for why this can never succeed.
    """
    return {}


def get_video_retention_curve(video_id: str, published_at: str) -> list[dict]:
    """
    Audience retention curve: [{t_pct, retention_pct}, ...] across the video's
    duration, at YouTube's native elapsedVideoTimeRatio grain (~2-3% buckets).
    """
    ya = _service()
    if ya is None:
        return []
    try:
        resp = ya.reports().query(
            ids="channel==MINE",
            startDate=_safe_start_date(published_at),
            endDate=date.today().isoformat(),
            metrics="audienceWatchRatio",
            dimensions="elapsedVideoTimeRatio",
            filters=f"video=={video_id}",
            sort="elapsedVideoTimeRatio",
        ).execute()
        rows = resp.get("rows", [])
        return [
            {"t_pct": round(float(r[0]) * 100, 1), "retention_pct": round(float(r[1]) * 100, 2)}
            for r in rows
        ]
    except Exception as exc:
        logger.debug(f"retention curve unavailable for {video_id}: {exc}")
        return []


def get_video_traffic_sources(video_id: str, published_at: str) -> dict:
    """Views broken down by traffic source type (SUGGESTED, SEARCH, BROWSE, ...)."""
    ya = _service()
    if ya is None:
        return {}
    try:
        resp = ya.reports().query(
            ids="channel==MINE",
            startDate=_safe_start_date(published_at),
            endDate=date.today().isoformat(),
            metrics="views",
            dimensions="insightTrafficSourceType",
            filters=f"video=={video_id}",
            sort="-views",
        ).execute()
        return {r[0]: int(r[1]) for r in resp.get("rows", [])}
    except Exception as exc:
        logger.debug(f"traffic sources unavailable for {video_id}: {exc}")
        return {}


def get_video_returning_viewers_pct(video_id: str, published_at: str) -> Optional[float]:
    """
    The public API has no direct 'returning viewer' metric. The standard proxy
    is the share of views from viewers who were already SUBSCRIBED at watch
    time (subscribedStatus dimension) — a channel building a returning
    audience sees this ratio climb video over video.
    """
    ya = _service()
    if ya is None:
        return None
    try:
        resp = ya.reports().query(
            ids="channel==MINE",
            startDate=_safe_start_date(published_at),
            endDate=date.today().isoformat(),
            metrics="views",
            dimensions="subscribedStatus",
            filters=f"video=={video_id}",
        ).execute()
        rows = resp.get("rows", [])
        total = sum(int(r[1]) for r in rows)
        if not total:
            return None
        subscribed = sum(int(r[1]) for r in rows if r[0] == "SUBSCRIBED")
        return round(subscribed / total * 100, 2)
    except Exception as exc:
        logger.debug(f"subscribed-status split unavailable for {video_id}: {exc}")
        return None


def get_full_video_analytics(video_id: str, published_at: str) -> dict:
    """
    One-stop call the Learning Agent uses per video: merges core metrics,
    impressions/CTR (if available), retention curve, traffic sources, and the
    returning-viewer proxy into a single normalized dict. Safe to call for
    every uploaded video on every learn cycle — each sub-call degrades
    independently rather than failing the whole record.
    """
    out: dict = {}
    out.update(get_video_core_metrics(video_id, published_at))
    out.update(get_video_impressions(video_id, published_at))
    out["retention_curve"] = get_video_retention_curve(video_id, published_at)
    out["traffic_sources"] = get_video_traffic_sources(video_id, published_at)
    out["returning_viewers_pct"] = get_video_returning_viewers_pct(video_id, published_at)
    return out


def analyze_retention_curve(curve: list[dict]) -> dict:
    """
    Find the single steepest drop-off point in a retention curve — the
    structural signal the Learning Agent needs to tell "topic problem" (flat
    low retention throughout) apart from "script/edit problem" (a sharp cliff
    at one specific point, e.g. right after the mid-video CTA).

    Returns {} if the curve has fewer than 3 points (not enough to be meaningful).
    """
    if len(curve) < 3:
        return {}
    steepest = max(
        range(1, len(curve)),
        key=lambda i: curve[i - 1]["retention_pct"] - curve[i]["retention_pct"],
    )
    drop_size = round(
        curve[steepest - 1]["retention_pct"] - curve[steepest]["retention_pct"], 2
    )
    return {
        "drop_at_pct": curve[steepest]["t_pct"],
        "drop_size_pct": drop_size,
        "retention_at_end_pct": curve[-1]["retention_pct"],
        "retention_at_30s_equivalent_pct": curve[min(2, len(curve) - 1)]["retention_pct"],
    }
