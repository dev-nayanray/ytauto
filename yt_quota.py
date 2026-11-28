"""
YouTube Data API quota guard.

The Data API's daily quota (10,000 units by default) resets at midnight
Pacific time. Once it is exhausted every further call fails with 403/429
"quotaExceeded" until then — previously each engine kept firing doomed
search.list calls (100 units each) and logging a wall of warnings.

* ``is_exhausted()``      -> skip YouTube calls until the next reset
* ``note_error(exc)``     -> call from an except block; marks the quota as
                             exhausted when the error says so
* ``record(units)``       -> rough per-day unit counter, shown on the dashboard
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jsonio import atomic_write_json, read_json

logger = logging.getLogger(__name__)

_STATE_FILE = Path(__file__).parent / "data" / "yt_quota.json"
_QUOTA_MARKERS = ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "Quota exceeded")


def _pacific_day() -> str:
    # Pacific time without a tz database: UTC-8 (PST) is close enough for a
    # reset boundary — at worst we resume calls an hour early in summer.
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def _state() -> dict:
    st = read_json(_STATE_FILE, default={}) or {}
    if st.get("day") != _pacific_day():
        st = {"day": _pacific_day(), "units": 0, "exhausted": False}
    return st


def is_exhausted() -> bool:
    return bool(_state().get("exhausted"))


def record(units: int) -> None:
    try:
        st = _state()
        st["units"] = int(st.get("units", 0)) + int(units)
        atomic_write_json(_STATE_FILE, st)
    except Exception:
        pass


def note_error(exc: BaseException) -> bool:
    """Mark the quota exhausted if *exc* is a quota error. Returns True if so."""
    text = str(exc)
    if any(m in text for m in _QUOTA_MARKERS):
        try:
            st = _state()
            if not st.get("exhausted"):
                logger.warning("YouTube Data API quota exhausted — pausing YouTube API calls until the daily reset.")
            st["exhausted"] = True
            atomic_write_json(_STATE_FILE, st)
        except Exception:
            pass
        return True
    return False


def summary() -> dict:
    st = _state()
    return {"day_pacific": st["day"], "units_used_estimate": st.get("units", 0),
            "exhausted": bool(st.get("exhausted")), "daily_limit_default": 10_000}
