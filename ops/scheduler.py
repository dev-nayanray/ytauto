"""
Operations calendar and the manager's background loop.

Calendar: for each channel, a 7-day plan of publish slots built from
  * the finished backlog (ready videos are published first — no new spend),
  * the Learning Agent's best upload day when its sample is reliable,
  * a cadence target (meditation 4/week, main 3/week by default),
  * audience-friendly default hours (meditation in the evening, tech late afternoon).
The plan is a proposal: the manager applies it with update_schedule /
approve_video, which are approval-tier actions.

Loop (started by the dashboard): sends the daily brief and weekly report at
their configured times, expires stale approval requests, and runs the watchdog
on its interval (Phase 5).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Optional

from ops import inventory, store
from ops import settings as ops_settings
from ops.tools import register

logger = logging.getLogger(__name__)

CADENCE = {"main": 3, "meditation": 4}          # target publishes per week
DEFAULT_HOUR = {"main": "17:00", "meditation": "20:00"}
ROLE_PIPELINES = {"main": ("main", "tutorial"), "meditation": ("meditation",)}
_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _best_day(role: str) -> Optional[str]:
    try:
        import agent_memory
        import channels
        ins = agent_memory.get_insights(channels.resolve(role) if role != "main" else None)
        if ins.get("sample_size_reliable") and ins.get("best_upload_day") in _DAYS:
            return ins["best_upload_day"]
    except Exception:
        pass
    return None


def _spread_days(n: int, start: date, prefer: Optional[str]) -> list[date]:
    """n days spread over the next 7, including the preferred weekday when known."""
    days = [start + timedelta(days=i) for i in range(7)]
    if n >= 7:
        return days
    step = 7 / max(1, n)
    picks = sorted({days[min(6, int(round(i * step)))] for i in range(n)})
    if prefer:
        pref = next((d for d in days if _DAYS[d.weekday()] == prefer), None)
        if pref and pref not in picks:
            picks[-1] = pref
            picks = sorted(set(picks))
    return picks


def plan_calendar(days: int = 7, start: Optional[date] = None) -> dict:
    import channels
    start = start or (date.today() + timedelta(days=1))
    sched = {}
    try:
        from ops.tools import schedules
        sched = schedules()
    except Exception:
        pass
    plan: list[dict] = []
    notes: list[str] = []
    for role in ("main", "meditation"):
        if not channels.resolve(role):
            continue
        backlog = [v for p in ROLE_PIPELINES[role] for v in inventory.list_videos(p, "ready", 100)]
        backlog.sort(key=lambda v: v.get("created_at") or "")
        prefer = _best_day(role)
        target = CADENCE[role] * max(1, days) // 7
        slots = _spread_days(target, start, prefer)
        for d in slots:
            item: dict[str, Any] = {"date": d.isoformat(), "weekday": _DAYS[d.weekday()],
                                    "time": DEFAULT_HOUR[role], "channel": role,
                                    "channel_title": channels.channel_title(role)}
            if backlog:
                v = backlog.pop(0)
                item.update(action="publish_backlog", slug=v["slug"], title=v["title"])
            else:
                item.update(action="make_new", pipeline=role if role == "meditation" else "main")
            plan.append(item)
        new_needed = sum(1 for p in plan if p["channel"] == role and p["action"] == "make_new")
        cfg = sched.get(role) or {}
        if new_needed and not cfg.get("enabled"):
            notes.append(f"{role}: {new_needed} new video(s) are needed this week but its daily auto-run is off "
                         f"— turn it on (update_schedule) or start runs manually.")
        if prefer:
            notes.append(f"{role}: the Learning Agent says {prefer} performs best, so a slot is placed there.")
        if backlog:
            notes.append(f"{role}: {len(backlog)} more finished video(s) still wait after this week — "
                         "consider publishing more often.")
    plan.sort(key=lambda p: (p["date"], p["time"]))
    return {"start": start.isoformat(), "days": days, "slots": plan, "notes": notes,
            "cadence_per_week": CADENCE, "default_hours_local": DEFAULT_HOUR}


@register("plan_calendar",
          "Propose a publishing calendar for the next N days per channel: which finished videos to publish on "
          "which day/time, where new videos are needed, and schedule changes to make. Read-only proposal.",
          "read", {"days": {"type": "integer", "description": "1-14, default 7"}})
def _t_plan_calendar(days: int = 7) -> dict:
    return plan_calendar(max(1, min(int(days or 7), 14)))


# ── Background loop ───────────────────────────────────────────────────────────

_STATE = "ops_scheduler_state"


def _due(hhmm: str, now: datetime, last_date: Optional[str], window_min: int = 120) -> bool:
    try:
        h, m = (int(x) for x in hhmm.split(":"))
    except (ValueError, AttributeError):
        return False
    due = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return last_date != now.date().isoformat() and due <= now <= due + timedelta(minutes=window_min)


def due_jobs(now: Optional[datetime] = None, state: Optional[dict] = None, cfg: Optional[dict] = None) -> list[str]:
    """Which scheduled jobs should fire now (pure function — easy to test)."""
    import state_store
    now = now or datetime.now()
    state = state if state is not None else (state_store.load(_STATE, default={}) or {})
    cfg = cfg or ops_settings.load()
    jobs = []
    if not cfg.get("enabled", True):
        return jobs
    db_ = cfg.get("daily_brief") or {}
    if db_.get("enabled") and _due(db_.get("time", "08:00"), now, state.get("daily")):
        jobs.append("daily")
    wr = cfg.get("weekly_report") or {}
    if wr.get("enabled") and now.weekday() == int(wr.get("weekday", 0)) \
            and _due(wr.get("time", "09:00"), now, state.get("weekly")):
        jobs.append("weekly")
    wd = cfg.get("watchdog") or {}
    if wd.get("enabled"):
        last = state.get("watchdog_at")
        try:
            last_dt = datetime.fromisoformat(last) if last else None
        except ValueError:
            last_dt = None
        if last_dt is None or now - last_dt >= timedelta(minutes=int(wd.get("interval_minutes", 30))):
            jobs.append("watchdog")
    return jobs


def _mark(job: str, now: datetime) -> None:
    import state_store

    def upd(cur):
        cur = dict(cur or {})
        if job == "watchdog":
            cur["watchdog_at"] = now.isoformat(timespec="seconds")
        else:
            cur[job] = now.date().isoformat()
        return cur
    state_store.update(_STATE, upd, default={})


async def run_job(job: str, broadcast=None) -> Any:
    from ops import reports
    if job in ("daily", "weekly"):
        rep = await asyncio.to_thread(reports.generate, job)
        await asyncio.to_thread(reports.deliver, rep)
        if broadcast:
            await broadcast({"type": "ops_report", "report": {k: rep[k] for k in ("id", "kind", "title", "created_at")}})
        return rep
    if job == "watchdog":
        from ops import watchdog
        result = await watchdog.run(actor="scheduler")
        if broadcast:
            await broadcast({"type": "ops_health", "summary": result.get("summary")})
        return result
    raise ValueError(job)


async def ops_loop(broadcast=None, tick_seconds: int = 60) -> None:
    """Started from the dashboard lifespan."""
    await asyncio.sleep(20)
    while True:
        try:
            now = datetime.now()
            cfg = ops_settings.load()
            store.expire_old_actions(float(cfg.get("pending_expiry_hours") or 72))
            for job in due_jobs(now, cfg=cfg):
                _mark(job, now)        # mark first: a failing job must not refire every minute
                try:
                    await run_job(job, broadcast)
                except Exception as exc:
                    logger.warning(f"ops job {job} failed: {exc}")
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug(f"ops loop error: {exc}")
        try:
            await asyncio.sleep(tick_seconds)
        except asyncio.CancelledError:
            break
