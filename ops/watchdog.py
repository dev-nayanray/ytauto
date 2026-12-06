"""
Watchdog: health checks across the whole system, safe self-repair, and alerts.

Each check returns findings {id, severity, title, detail, fix?}. Severity is
ok | info | warning | critical. Only two repairs ever run by themselves (and
only when watchdog.auto_fix is on):
  * remove a run-lock file whose process is dead (the pipelines would take it
    over anyway; removing it stops the dashboard showing a phantom run)
  * remove a stop flag left behind when nothing is running
Anything else is reported, and where a tool can fix it the finding names that
tool so the manager can propose it (approval-tier tools still need the owner).
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ops import inventory, store
from ops import settings as ops_settings
from ops.tools import register

logger = logging.getLogger(__name__)

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2, "ok": 3}
_NOTIFY_STATE = "ops_watchdog_notified"
_LAST = "ops_health_last"
RENOTIFY_HOURS = 12


def _f(fid: str, severity: str, title: str, detail: str = "", fix: Optional[dict] = None,
       auto_fix: Optional[str] = None) -> dict:
    d: dict[str, Any] = {"id": fid, "severity": severity, "title": title, "detail": detail}
    if fix:
        d["fix"] = fix
    if auto_fix:
        d["auto_fix"] = auto_fix
    return d


def _base() -> Path:
    return Path(__file__).resolve().parent.parent


# ── Checks ────────────────────────────────────────────────────────────────────

def check_run_control() -> list[dict]:
    import runcontrol
    out = []
    pairs = (("main", runcontrol.LOCK_FILE, runcontrol.STOP_FILE),
             ("meditation", runcontrol.MEDITATION_LOCK_FILE, runcontrol.MEDITATION_STOP_FILE),
             ("tutorial", runcontrol.TUTORIAL_LOCK_FILE, getattr(runcontrol, "TUTORIAL_STOP_FILE", None)))
    for name, lock, stop in pairs:
        holder = runcontrol.lock_holder(lock)
        if Path(lock).exists() and holder is None:
            out.append(_f(f"stale_lock_{name}", "info", f"Leftover run lock for the {name} pipeline",
                          "The process that held it is gone.", auto_fix=f"remove_lock:{name}"))
        if stop and Path(stop).exists() and holder is None:
            out.append(_f(f"stale_stop_{name}", "info", f"Leftover stop flag for the {name} pipeline",
                          "Nothing is running, so the flag is stale.", auto_fix=f"clear_stop:{name}"))
    return out


def check_stuck_videos(max_hours: float = 6) -> list[dict]:
    from ops.tools import running_pipelines
    out = []
    try:
        import db
        states = db.get_video_states()
    except Exception as exc:
        return [_f("db_states", "warning", "Could not read video states", str(exc)[:200])]
    running = running_pipelines()
    now = datetime.now(timezone.utc)
    terminal = {"published", "rejected", "failed", "held", "approved", "scheduled", "gate_passed"}
    stuck, failed = [], []
    for s in states:
        try:
            at = datetime.fromisoformat(str(s.get("state_updated_at")).replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        age_h = (now - at).total_seconds() / 3600
        if s["state"] == "failed" and age_h <= 24:
            failed.append(s)
        elif s["state"] not in terminal and age_h > max_hours:
            stuck.append((s, age_h))
    if stuck and not running.get("main") and not running.get("meditation") and not running.get("tutorial"):
        names = ", ".join(f"{s['slug']} ({s['state']}, {h:.0f}h)" for s, h in stuck[:5])
        out.append(_f("stuck_videos", "warning", f"{len(stuck)} video(s) stopped mid-pipeline",
                      f"{names}. Re-running the pipeline resumes them (each stage is skipped if done).",
                      fix={"tool": "start_pipeline", "params": {"pipeline": "main", "count": 1}}))
    if failed:
        err = (failed[0].get("last_error") or "")[:200]
        out.append(_f("failed_videos", "warning", f"{len(failed)} video(s) failed in the last 24h",
                      f"Latest: {failed[0]['slug']}: {err}"))
    return out


def check_services() -> list[dict]:
    out = []
    try:
        import cost_tracker as ct
        if ct.is_anthropic_known_exhausted():
            out.append(_f("anthropic_credit", "critical", "Anthropic credit is exhausted",
                          "Scripts, SEO and the AI Manager can't run. Top up in the Anthropic console."))
        b = ct.check_budget()
        if not b["within_budget"]:
            out.append(_f("budget", "critical", "Monthly AI budget is used up",
                          f"${b['spent']:.2f} of ${b['budget']:.2f} — the pipeline refuses new videos."))
        elif b["pct_used"] >= 85:
            out.append(_f("budget", "warning", f"Monthly AI budget is {b['pct_used']:.0f}% used",
                          f"${b['spent']:.2f} of ${b['budget']:.2f}."))
    except Exception as exc:
        logger.debug(f"cost checks: {exc}")
    try:
        import yt_quota
        q = yt_quota.summary()
        if q.get("exhausted"):
            out.append(_f("yt_quota", "warning", "YouTube API quota is exhausted for today",
                          "Uploads and analytics resume after midnight Pacific time."))
        elif q.get("units_used_estimate", 0) > 8000:
            out.append(_f("yt_quota", "info", "YouTube quota is running low",
                          f"~{q['units_used_estimate']} of 10,000 units used today."))
    except Exception:
        pass
    try:
        from config import validate_config
        for level, msg in validate_config(for_pipeline=True):
            if level == "error":
                out.append(_f(f"config_{abs(hash(msg)) % 10**6}", "critical", "Configuration problem", msg))
    except Exception:
        pass
    return out


def check_disk() -> list[dict]:
    out = []
    seen = set()
    paths = [_base()] + [p for p in inventory.pipeline_roots().values() if p]
    for p in paths:
        try:
            probe = p if p.exists() else p.parent
            anchor = probe.resolve().anchor or str(probe)
            if anchor in seen:
                continue
            seen.add(anchor)
            free_gb = shutil.disk_usage(str(probe)).free / 1e9
        except Exception:
            continue
        if free_gb < 2:
            out.append(_f(f"disk_{anchor}", "critical", f"Disk {anchor} is almost full ({free_gb:.1f} GB free)",
                          "Renders will fail. Move or delete old renders (the work/ folders are the largest)."))
        elif free_gb < 8:
            out.append(_f(f"disk_{anchor}", "warning", f"Disk {anchor} is low ({free_gb:.1f} GB free)",
                          "Long 4K meditation renders need 10+ GB. Clean up old work/ folders soon."))
    return out


def check_channels() -> list[dict]:
    out = []
    try:
        import channels
        for ch in channels.overview().get("channels", []):
            if ch.get("error"):
                out.append(_f(f"channel_{ch['id']}", "critical" if ch.get("roles") else "warning",
                              f"Channel {ch.get('title') or ch['id']}: {ch['error']}",
                              "Reconnect it on the Account page — uploads to it will fail until then."))
        for role in ("main", "meditation"):
            if not channels.resolve(role):
                out.append(_f(f"role_{role}", "info", f"No channel is assigned to the {role} pipeline",
                              "Assign one on the Account page."))
    except Exception as exc:
        out.append(_f("channels", "warning", "Could not check channel logins", str(exc)[:200]))
    return out


def check_schedules(now: Optional[datetime] = None) -> list[dict]:
    from jsonio import read_json
    out = []
    now = now or datetime.now()
    base = _base()
    cfg = read_json(base / "schedule.json", default={}) or {}
    items = (("main", cfg, base / "data" / "scheduler_state.json"),
             ("meditation", cfg.get("meditation") or {}, base / "data" / "meditation_scheduler_state.json"))
    for name, sc, state_file in items:
        if not sc.get("enabled"):
            continue
        if name == "meditation" and sc.get("slots") is not None:     # several runs a day: look for skipped ones
            hist = (read_json(state_file, default={}) or {}).get("history") or []
            cutoff = (now - timedelta(days=1)).isoformat()
            missed = [h["slot"] for h in hist if h.get("outcome") == "skipped" and str(h.get("at")) >= cutoff]
            if missed:
                out.append(_f("schedule_missed_meditation", "warning",
                              f"{len(missed)} scheduled meditation run(s) did not happen: {', '.join(missed[-3:])}",
                              "The app must be open (dashboard or desktop app) and free at the scheduled time.",
                              fix={"tool": "start_pipeline", "params": {"pipeline": "meditation", "count": 1}}))
            continue
        try:
            h, m = (int(x) for x in str(sc.get("time", "09:00")).split(":"))
        except ValueError:
            continue
        due = now.replace(hour=h, minute=m, second=0, microsecond=0)
        last = (read_json(state_file, default={}) or {}).get("last_fired_date")
        expected = now.date() if now >= due + timedelta(hours=3) else (now - timedelta(days=1)).date()
        if last and last < expected.isoformat():
            out.append(_f(f"schedule_missed_{name}", "warning",
                          f"The {name} daily schedule did not run on {expected.isoformat()}",
                          f"Last run: {last}. The dashboard must be running at the scheduled time.",
                          fix={"tool": "start_pipeline", "params": {"pipeline": name, "count": int(sc.get("count", 1))}}))
    return out


def check_backlog() -> list[dict]:
    out = []
    now = datetime.now(timezone.utc)
    old_held = []
    for v in inventory.list_videos("all", "held", 200):
        f = Path(v["dir"]) / "held_for_review.json"
        try:
            age_h = (now - datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)).total_seconds() / 3600
        except OSError:
            continue
        if age_h > 48:
            old_held.append(v)
    if old_held:
        out.append(_f("held_old", "info", f"{len(old_held)} held video(s) waiting more than 2 days",
                      ", ".join(v["slug"] for v in old_held[:5]) + " — approve or reject them."))
    ready = inventory.list_videos("all", "ready", 500)
    if len(ready) >= 5:
        out.append(_f("ready_backlog", "info", f"{len(ready)} finished videos are not published",
                      "Ask me for a publishing calendar (plan_calendar)."))
    old_pending = [a for a in store.list_actions("pending", 100)
                   if a["created_at"] < (now - timedelta(hours=24)).isoformat(timespec="seconds")]
    if old_pending:
        out.append(_f("approvals_old", "info", f"{len(old_pending)} approval request(s) older than a day",
                      "They expire automatically after the configured time."))
    return out


def check_log_errors(window_minutes: int = 60) -> list[dict]:
    path = _base() / "log.txt"
    if not path.exists():
        return []
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 500_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    cutoff = (datetime.now() - timedelta(minutes=window_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    errs = [ln for ln in lines if ln[:19] >= cutoff and ("[ERROR]" in ln or "[CRITICAL]" in ln)]
    if len(errs) >= 5:
        from security import redact
        return [_f("log_errors", "warning", f"{len(errs)} errors in the log in the last hour",
                   redact(errs[-1])[:300])]
    return []


CHECKS = (check_run_control, check_stuck_videos, check_services, check_disk, check_channels,
          check_schedules, check_backlog, check_log_errors)


def run_checks() -> list[dict]:
    findings: list[dict] = []
    for chk in CHECKS:
        try:
            findings += chk()
        except Exception as exc:
            findings.append(_f(f"check_{chk.__name__}", "info", f"Check {chk.__name__} failed", str(exc)[:200]))
    findings.sort(key=lambda f: SEVERITY_ORDER.get(f["severity"], 9))
    return findings


# ── Repairs ───────────────────────────────────────────────────────────────────

def apply_auto_fix(finding: dict, actor: str = "watchdog") -> Optional[str]:
    import runcontrol
    spec = finding.get("auto_fix") or ""
    kind, _, name = spec.partition(":")
    locks = {"main": runcontrol.LOCK_FILE, "meditation": runcontrol.MEDITATION_LOCK_FILE,
             "tutorial": runcontrol.TUTORIAL_LOCK_FILE}
    stops = {"main": runcontrol.STOP_FILE, "meditation": runcontrol.MEDITATION_STOP_FILE,
             "tutorial": getattr(runcontrol, "TUTORIAL_STOP_FILE", None)}
    done = None
    if kind == "remove_lock" and name in locks:
        if runcontrol.lock_holder(locks[name]) is None:     # re-check right before acting
            Path(locks[name]).unlink(missing_ok=True)
            done = f"removed stale {name} run lock"
    elif kind == "clear_stop" and name in stops and stops[name]:
        if runcontrol.lock_holder(locks[name]) is None:
            runcontrol.clear_stop(stops[name])
            done = f"cleared stale {name} stop flag"
    if done:
        store.audit(actor, "auto_fix", "safe", {"finding": finding["id"]}, "ok", done)
    return done


def _summary(findings: list[dict]) -> dict:
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in ("critical", "warning", "info")}
    status = "critical" if counts["critical"] else "warning" if counts["warning"] else "ok"
    return {"status": status, **counts, "score": health_score(counts)}


def health_score(counts: dict) -> int:
    """0-100 from the open findings: each critical costs 20 points, each warning 7, each note 1."""
    lost = 20 * counts.get("critical", 0) + 7 * counts.get("warning", 0) + counts.get("info", 0)
    return max(0, min(100, 100 - lost))


_HISTORY = "ops_health_history"


def history(limit: int = 48) -> list[dict]:
    import state_store
    return (state_store.load(_HISTORY, default=[]) or [])[-limit:]


def _record_history(result: dict) -> None:
    import state_store
    point = {"at": result["checked_at"], "score": result["summary"]["score"], "status": result["summary"]["status"]}
    state_store.update(_HISTORY, lambda cur: (list(cur or []) + [point])[-96:], default=[])


async def run(actor: str = "watchdog", fix: Optional[bool] = None, notify: bool = True) -> dict:
    import state_store
    cfg = ops_settings.load()
    findings = await asyncio.to_thread(run_checks)
    fixed = []
    allow_fix = (cfg.get("watchdog") or {}).get("auto_fix", True) if fix is None else fix
    if allow_fix and cfg.get("autonomy") != "observe":
        for f in findings:
            if f.get("auto_fix"):
                msg = apply_auto_fix(f, actor)
                if msg:
                    fixed.append(msg)
                    f["fixed"] = True
    remaining = [f for f in findings if not f.get("fixed")]
    result = {"checked_at": store.now(), "summary": _summary(remaining), "findings": remaining, "auto_fixed": fixed}
    state_store.save(_LAST, result)
    try:
        _record_history(result)
    except Exception as exc:
        logger.debug(f"health history not saved: {exc}")
    if notify and cfg.get("notify_telegram", True):
        await asyncio.to_thread(_notify, remaining)
    return result


def _notify(findings: list[dict]) -> None:
    """Telegram alert for new warning/critical findings (each repeats at most every 12 h)."""
    import state_store
    now = datetime.now(timezone.utc)
    sent = state_store.load(_NOTIFY_STATE, default={}) or {}
    fresh = []
    for f in findings:
        if f["severity"] not in ("critical", "warning"):
            continue
        last = sent.get(f["id"])
        if last and now - datetime.fromisoformat(last) < timedelta(hours=RENOTIFY_HOURS):
            continue
        fresh.append(f)
    if not fresh:
        return
    try:
        import telegram_bot as tg
        lines = ["🩺 <b>System check</b>"]
        for f in fresh[:8]:
            icon = "🔴" if f["severity"] == "critical" else "🟠"
            lines.append(f"{icon} <b>{tg.esc(f['title'])}</b>\n{tg.esc(f.get('detail', ''))[:300]}")
        if tg.send("\n\n".join(lines)):
            for f in fresh:
                sent[f["id"]] = now.isoformat()
            state_store.save(_NOTIFY_STATE, sent)
    except Exception as exc:
        logger.debug(f"watchdog notify failed: {exc}")


def last_result() -> Optional[dict]:
    import state_store
    return state_store.load(_LAST, default=None)


# ── Tools ─────────────────────────────────────────────────────────────────────

@register("health_check",
          "Run every system health check now: run locks, stuck/failed videos, Anthropic credit, budget, "
          "YouTube quota, config, disk space, channel logins, missed schedules, review backlog and log errors. "
          "Returns findings with severity and the suggested fix.", "read")
async def _t_health_check() -> dict:
    findings = await asyncio.to_thread(run_checks)
    return {"summary": _summary(findings), "findings": findings}


@register("repair_system",
          "Apply the safe automatic repairs the health check found (remove dead run-lock files and stale stop "
          "flags). Nothing else is changed.", "safe")
async def _t_repair() -> dict:
    res = await run(actor="manager", fix=True, notify=False)
    return {"auto_fixed": res["auto_fixed"], "summary": res["summary"]}
