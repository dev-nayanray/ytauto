"""
Reports: daily brief, weekly report, per-channel report, and earnings / YPP status.

Every report starts from a deterministic data snapshot (no AI needed), then the
manager writes it up in plain, human language with one Claude call. If Claude is
unavailable (no key, budget reached, credit exhausted) the report is still made
from a template, so the owner always gets their numbers.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import date, timedelta
from typing import Any, Optional

from ops import auditor, inventory, store
from ops import settings as ops_settings
from ops.tools import register

logger = logging.getLogger(__name__)

REPORT_KINDS = ("daily", "weekly", "channel")
REVENUE_SCOPE = "https://www.googleapis.com/auth/yt-analytics-monetary.readonly"
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"


# ── Earnings / YPP ────────────────────────────────────────────────────────────

def earnings_status(channel: str = "main") -> dict:
    """
    12-month watch hours and subscribers vs the YouTube Partner Program bar, and
    estimated revenue when the channel's login has the monetary-analytics scope.
    """
    import channels
    key = (channel or "main").strip()
    out: dict[str, Any] = {"channel": key, "title": channels.channel_title(key)}
    if not channels.is_connected(key):
        return {**out, "error": "channel is not connected"}
    sc = set(channels.scopes(key))
    subs = None
    try:
        ov = channels.overview()
        cid = channels.resolve(key) or key
        row = next((c for c in ov.get("channels", []) if c["id"] == cid), None)
        if row and row.get("live"):
            subs = row["live"]["subscribers"]
    except Exception:
        pass
    out["subscribers"] = subs
    if ANALYTICS_SCOPE not in sc:
        out["note"] = ("Watch hours need a full-access login for this channel "
                       "(Account page → Connect with full access).")
        out["ypp"] = _ypp(subs, None)
        return out
    try:
        from googleapiclient.discovery import build
        from upload import load_credentials
        creds = load_credentials(channels.token_path(key))
        ya = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
        end = date.today()
        metrics = "views,estimatedMinutesWatched,subscribersGained,subscribersLost"
        has_rev = REVENUE_SCOPE in sc
        if has_rev:
            metrics += ",estimatedRevenue"
        resp = ya.reports().query(ids="channel==MINE", startDate=(end - timedelta(days=365)).isoformat(),
                                  endDate=end.isoformat(), metrics=metrics).execute()
        row = dict(zip([h["name"] for h in resp.get("columnHeaders", [])], (resp.get("rows") or [[]])[0]))
        hours = round(float(row.get("estimatedMinutesWatched", 0) or 0) / 60, 1)
        out["last_365_days"] = {"views": int(row.get("views", 0) or 0), "watch_hours": hours,
                                "net_subscribers": int(row.get("subscribersGained", 0) or 0)
                                - int(row.get("subscribersLost", 0) or 0)}
        if has_rev:
            out["estimated_revenue_365d_usd"] = round(float(row.get("estimatedRevenue", 0) or 0), 2)
            m = ya.reports().query(ids="channel==MINE", startDate=(end - timedelta(days=28)).isoformat(),
                                   endDate=end.isoformat(), metrics="estimatedRevenue").execute()
            out["estimated_revenue_28d_usd"] = round(float(((m.get("rows") or [[0]])[0] or [0])[0] or 0), 2)
        else:
            out["revenue_note"] = ("Revenue is not tracked: the channel's login lacks the "
                                   "yt-analytics-monetary.readonly permission (only useful once the channel is in YPP).")
        out["ypp"] = _ypp(subs, hours)
    except Exception as exc:
        msg = str(exc)
        out["error"] = ("The channel's login expired — reconnect it." if "invalid_grant" in msg
                        else f"YouTube Analytics failed: {msg[:200]}")
        out["ypp"] = _ypp(subs, None)
    return out


def _ypp(subs: Optional[int], hours: Optional[float]) -> dict:
    d: dict[str, Any] = {"subscribers_needed": 1000, "watch_hours_needed": 4000}
    if subs is not None:
        d["subscribers_pct"] = min(100.0, round(subs / 10, 1))
        d["subscribers_to_go"] = max(0, 1000 - subs)
    if hours is not None:
        d["watch_hours_pct"] = min(100.0, round(hours / 40, 1))
        d["watch_hours_to_go"] = max(0.0, round(4000 - hours, 1))
    d["eligible"] = bool(subs is not None and hours is not None and subs >= 1000 and hours >= 4000)
    return d


# ── Snapshot ──────────────────────────────────────────────────────────────────

def _roles() -> list[str]:
    try:
        import channels
        return [r for r in ("main", "meditation") if channels.resolve(r)]
    except Exception:
        return ["main"]


def snapshot(kind: str = "daily", channel: Optional[str] = None) -> dict:
    snap: dict[str, Any] = {"kind": kind, "date": date.today().isoformat()}
    try:
        snap["videos_by_pipeline"] = inventory.counts()
    except Exception as exc:
        snap["videos_error"] = str(exc)[:200]
    try:
        from ops.tools import running_pipelines
        snap["running"] = running_pipelines()
    except Exception:
        pass
    roles = [channel] if channel else _roles()
    snap["channels"] = {}
    for r in roles:
        try:
            card = auditor.channel_scorecard(r)
            snap["channels"][r] = {k: card.get(k) for k in (
                "title", "health_score", "grade", "subscribers", "total_views", "uploads_last_30_days",
                "days_since_last_upload", "next_scheduled_upload", "backlog_ready", "held_for_review",
                "ypp", "video_quality", "recommendations", "connection_problem")}
        except Exception as exc:
            snap["channels"][r] = {"error": str(exc)[:200]}
            continue
        try:
            e = earnings_status(r)
            snap["channels"][r]["earnings"] = {k: e.get(k) for k in (
                "last_365_days", "ypp", "estimated_revenue_28d_usd", "estimated_revenue_365d_usd",
                "note", "revenue_note", "error") if e.get(k) is not None}
        except Exception as exc:
            logger.debug(f"earnings for {r}: {exc}")
    try:
        import cost_tracker as ct
        s = ct.get_summary()
        snap["costs"] = {"this_month_usd": s.get("this_month_cost_usd"), "this_week_usd": s.get("this_week_cost_usd"),
                         "avg_per_video_usd": s.get("avg_cost_per_video"), "budget": ct.check_budget()}
    except Exception:
        pass
    snap["pending_approvals"] = [{"id": a["id"], "tool": a["tool"], "params": a["params"]}
                                 for a in store.list_actions("pending", 20)]
    try:
        held = inventory.list_videos("all", "held", 20)
        snap["held_videos"] = [{"slug": v["slug"], "title": v["title"], "reason": v.get("held_reason")} for v in held]
    except Exception:
        pass
    try:
        from ops import watchdog
        snap["health_findings"] = [f for f in watchdog.run_checks() if f["severity"] != "ok"][:15]
    except Exception:
        pass
    if kind in ("weekly", "channel"):
        for r in roles:
            try:
                opp = auditor.trend_opportunities(r)
                snap.setdefault("opportunities", {})[r] = {k: opp.get(k) for k in (
                    "proven_topics", "unused_themes", "queued_keywords") if opp.get(k)}
                g = opp.get("growth") or {}
                snap["opportunities"][r]["next_publish_idea"] = g.get("publish_tomorrow")
                snap["opportunities"][r]["low_competition"] = (g.get("low_competition_opportunities") or [])[:5]
            except Exception:
                pass
        try:
            snap["recent_video_audit"] = auditor.audit_recent("all", 12)
            snap["recent_video_audit"].pop("videos", None)
        except Exception:
            pass
    return snap


# ── Writing ───────────────────────────────────────────────────────────────────

_PROMPTS = {
    "daily": "Write today's short morning brief for the owner (max ~250 words): headline status, what "
             "happened, what needs their decision today (approvals, held videos, problems), and the top 3 "
             "actions you recommend.",
    "weekly": "Write the weekly operations report for the owner (max ~600 words): headline, each channel's "
              "growth and Partner Program progress, content quality findings, costs, system health, content "
              "opportunities for next week, and a prioritized plan of 3-5 steps.",
    "channel": "Write a channel report for the owner (max ~450 words): where the channel stands, what is "
               "working, what is weak, Partner Program progress, and a concrete 2-week plan.",
}


def _write_with_claude(kind: str, snap: dict) -> Optional[str]:
    from ops import manager
    cfg = ops_settings.load()
    ok, why = manager.preflight(cfg)
    if not ok:
        logger.info(f"ops report written from template: {why}")
        return None
    import anthropic
    import config
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    prompt = (_PROMPTS[kind] + " Use Markdown with short sections. Use only numbers from the data; say when "
              "something is unknown. Never promise earnings.\n\nData:\n" + json.dumps(snap, default=str)[:60000])
    resp = client.beta.messages.create(
        model=cfg.get("model") or "claude-opus-5-5", max_tokens=8000, betas=manager.BETAS, fallbacks="default",
        output_config={"effort": "low"},
        system=manager.SYSTEM_PROMPT.format(name=cfg.get("persona_name") or "Rafi"),
        messages=[{"role": "user", "content": prompt}])
    try:
        from cost_tracker import log_usage
        log_usage(f"ops_report_{kind}", resp.model, resp.usage.input_tokens, resp.usage.output_tokens)
    except Exception:
        pass
    if resp.stop_reason not in ("end_turn", "max_tokens"):
        return None
    text = "\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    return text or None


def template_report(kind: str, snap: dict) -> str:
    lines = [f"# {'Daily brief' if kind == 'daily' else 'Weekly report' if kind == 'weekly' else 'Channel report'}"
             f" — {snap['date']}", ""]
    for role, c in (snap.get("channels") or {}).items():
        if c.get("error"):
            lines.append(f"- **{role}**: could not be read ({c['error']})")
            continue
        ypp = c.get("ypp") or {}
        lines.append(f"## {c.get('title') or role} — health {c.get('health_score')} ({c.get('grade')})")
        lines.append(f"- Subscribers: {c.get('subscribers', '?')} · uploads in 30 days: {c.get('uploads_last_30_days')}"
                     f" · ready to publish: {c.get('backlog_ready')} · held: {c.get('held_for_review')}")
        if ypp:
            lines.append(f"- Partner Program: subscribers {ypp.get('subscribers_pct', '?')}%, "
                         f"watch hours {ypp.get('watch_hours_pct', '?')}%")
        for r in c.get("recommendations") or []:
            lines.append(f"- ➜ {r}")
        lines.append("")
    if snap.get("pending_approvals"):
        lines.append(f"**{len(snap['pending_approvals'])} action(s) wait for your approval.**")
    if snap.get("held_videos"):
        lines.append(f"**{len(snap['held_videos'])} video(s) held for review.**")
    for f in snap.get("health_findings") or []:
        lines.append(f"- ⚠ {f.get('title')}: {f.get('detail', '')}")
    costs = snap.get("costs") or {}
    if costs:
        lines.append(f"\nAI spend this month: ${costs.get('this_month_usd', 0):.2f} of "
                     f"${(costs.get('budget') or {}).get('budget', 0):.2f} budget.")
    return "\n".join(lines).strip()


def generate(kind: str = "daily", channel: Optional[str] = None, use_ai: bool = True) -> dict:
    if kind not in REPORT_KINDS:
        raise ValueError(f"kind must be one of {REPORT_KINDS}")
    snap = snapshot(kind, channel)
    body = None
    if use_ai:
        try:
            body = _write_with_claude(kind, snap)
        except Exception as exc:
            logger.warning(f"ops report AI write-up failed: {exc}")
    body = body or template_report(kind, snap)
    title = {"daily": "Daily brief", "weekly": "Weekly report", "channel": f"Channel report — {channel or 'main'}"}[kind]
    return store.save_report(kind, f"{title} {snap['date']}", body, snap)


# ── Delivery ──────────────────────────────────────────────────────────────────

def markdown_to_telegram(md: str, limit: int = 3800) -> str:
    out = []
    for line in md.splitlines():
        s = html.escape(line, quote=False)
        s = re.sub(r"^#{1,6}\s*(.+)$", r"<b>\1</b>", s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"^\s*[-*]\s+", "• ", s)
        out.append(s)
    text = "\n".join(out)
    if len(text) > limit:
        cut = text[:limit]
        # never leave an unclosed tag at the cut
        cut = re.sub(r"<[^>]*$", "", cut)
        for tag in ("b", "i", "code"):
            if cut.count(f"<{tag}>") > cut.count(f"</{tag}>"):
                cut += f"</{tag}>"
        text = cut + "\n… (full report on the dashboard: AI Manager → Reports)"
    return text


def deliver(report: dict) -> bool:
    if not ops_settings.load().get("notify_telegram", True):
        return False
    try:
        import telegram_bot as tg
        return tg.send(f"🧭 <b>{html.escape(report['title'])}</b>\n\n" + markdown_to_telegram(report["body"]))
    except Exception as exc:
        logger.debug(f"report delivery failed: {exc}")
        return False


# ── Tools ─────────────────────────────────────────────────────────────────────

@register("earnings_status",
          "Earnings and YouTube Partner Program status for a channel: 12-month watch hours, subscribers, "
          "progress to 1,000 subs / 4,000 hours, and estimated revenue when the login allows it.", "read",
          {"channel": {"type": "string", "description": "main (default), meditation or a channel id"}})
def _t_earnings(channel: str = "main") -> dict:
    return earnings_status(channel or "main")


@register("generate_report",
          "Write and save a report (daily brief, weekly report, or a channel report) and optionally send it "
          "to Telegram. Returns the report text.", "safe",
          {"kind": {"type": "string", "enum": list(REPORT_KINDS)},
           "channel": {"type": "string"}, "send_telegram": {"type": "boolean"}}, ["kind"])
async def _t_generate_report(kind: str, channel: str = "", send_telegram: bool = False) -> dict:
    rep = await asyncio.to_thread(generate, kind, channel or None)
    sent = await asyncio.to_thread(deliver, rep) if send_telegram else False
    return {"report_id": rep["id"], "title": rep["title"], "body": rep["body"], "sent_to_telegram": sent}


@register("list_reports", "Recent saved reports (id, kind, title, date).", "read",
          {"kind": {"type": "string", "enum": ["daily", "weekly", "channel", "all"]}})
def _t_list_reports(kind: str = "all") -> dict:
    return {"reports": store.list_reports(None if kind in ("", "all") else kind, 20)}
