"""
API cost tracker for ytauto.

Logs every Anthropic API call (tokens + USD) to the SQLite `cost_log` table
(data/ytauto.db). An existing cost_log.json is imported once, then renamed to
cost_log.json.migrated. Call log_usage() immediately after each
client.messages.create().
"""
import json
import logging

from jsonio import atomic_write_text as _atomic_write_text
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_BASE = Path(__file__).parent
COST_LOG_FILE = _BASE / "cost_log.json"
_HEALTH_FILE = _BASE / "anthropic_health.json"
_ALERT_COOLDOWN_HOURS = 12

# USD per million tokens — update when Anthropic adjusts pricing
MODEL_PRICING: dict[str, dict[str, float]] = {
    "claude-opus-5-5":            {"input": 4.00,  "output": 20.00},
    "claude-opus-5":              {"input": 5.00,  "output": 25.00},
    "claude-sonnet-5-5":          {"input": 2.00,  "output": 10.00},
    "claude-sonnet-5":            {"input": 2.00,  "output": 10.00},
    "claude-haiku-5-5":           {"input": 0.10,  "output": 0.50},
    "claude-sonnet-4-6":          {"input": 3.00,  "output": 15.00},
    "claude-opus-4-8":            {"input": 5.00,  "output": 25.00},
    "claude-opus-4-7":            {"input": 5.00,  "output": 25.00},
    "claude-opus-4-6":            {"input": 5.00,  "output": 25.00},
    "claude-haiku-4-5":           {"input": 1.00,  "output": 5.00},
    "claude-haiku-4-5-20251001":  {"input": 1.00,  "output": 5.00},
    "claude-3-5-sonnet-20241022": {"input": 3.00,  "output": 15.00},
    "claude-3-5-haiku-20241022":  {"input": 0.80,  "output": 4.00},
    "claude-3-opus-20240229":     {"input": 15.00, "output": 75.00},
    "default":                    {"input": 3.00,  "output": 15.00},
}


_COLS = ("id", "timestamp", "slug", "keyword", "stage", "model",
         "input_tokens", "output_tokens", "cost_usd", "run_id", "estimated")
_migrated = False


def _insert_entries(entries: list[dict]) -> None:
    import db
    rows = [(
        e.get("id") or str(uuid.uuid4()), e["timestamp"], e.get("slug") or "",
        e.get("keyword") or "", e["stage"], e["model"], int(e.get("input_tokens", 0)),
        int(e.get("output_tokens", 0)), float(e.get("cost_usd", 0.0)),
        e.get("run_id") or "", 1 if e.get("estimated") else 0,
    ) for e in entries]
    with db.get_conn() as conn:
        conn.executemany(
            f"INSERT OR IGNORE INTO cost_log ({','.join(_COLS)}) VALUES ({','.join('?' * len(_COLS))})",
            rows,
        )


def _migrate_json_once() -> None:
    """Import the legacy cost_log.json into SQLite exactly once."""
    global _migrated
    if _migrated:
        return
    _migrated = True
    if not COST_LOG_FILE.exists():
        return
    try:
        entries = json.loads(COST_LOG_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        # Never silently drop history: leave the file in place for a human.
        logger.error(f"cost_log.json is unreadable ({exc}) — not migrated, please inspect it")
        return
    try:
        _insert_entries([e for e in entries if isinstance(e, dict) and "timestamp" in e])
        COST_LOG_FILE.rename(COST_LOG_FILE.with_suffix(".json.migrated"))
        logger.info(f"Migrated {len(entries)} cost entries from cost_log.json into SQLite")
    except Exception as exc:
        logger.error(f"cost_log.json migration failed: {exc}")


def _load() -> list[dict]:
    import db
    _migrate_json_once()
    try:
        with db.get_conn() as conn:
            rows = conn.execute(f"SELECT {','.join(_COLS)} FROM cost_log ORDER BY timestamp").fetchall()
    except Exception as exc:
        logger.warning(f"cost_log read failed: {exc}")
        return []
    out = []
    for r in rows:
        e = dict(r)
        e["estimated"] = bool(e["estimated"])
        out.append(e)
    return out


def compute_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    pricing = MODEL_PRICING.get(model) or MODEL_PRICING["default"]
    return (input_tokens * pricing["input"] + output_tokens * pricing["output"]) / 1_000_000


# The meditation pipeline runs one video per process: it sets this so costs logged deep inside a step
# (e.g. the footage Vision check) still count toward that video.
_default_slug = ""


def set_default_slug(slug: str) -> None:
    global _default_slug
    _default_slug = slug or ""


def _slug_for(stage: str, slug: str) -> str:
    return slug or (_default_slug if (stage or "").startswith("meditation_") else "")


def log_usage(
    stage: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    slug: str = "",
    keyword: str = "",
    run_id: str = "",
) -> float:
    """Append one API call entry. Returns cost in USD."""
    cost = compute_cost(model, input_tokens, output_tokens)
    slug = _slug_for(stage, slug)
    _migrate_json_once()
    _insert_entries([{
        "id":            str(uuid.uuid4()),
        "timestamp":     datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
        "slug":          slug,
        "keyword":       keyword,
        "stage":         stage,
        "model":         model,
        "input_tokens":  input_tokens,
        "output_tokens": output_tokens,
        "cost_usd":      round(cost, 6),
        "run_id":        run_id,
    }])
    logger.info(
        f"API cost: {stage} ${cost:.4f} "
        f"({input_tokens:,}in / {output_tokens:,}out) slug={slug or '—'}"
    )
    return cost


# ── Anthropic API health tracking ────────────────────────────────────────────────
#
# Why this exists
# ----------------
# Every engine (script, titles, hooks, thumbnails, competitor analysis,
# growth intelligence) wraps its own Anthropic calls in try/except and logs
# a warning on failure — reasonable in isolation, but with no shared memory
# of "is the account even working right now," a persistent failure (an
# exhausted credit balance, an expired key, anything account-level rather
# than call-level) meant every engine kept retrying every single sub-call,
# every cycle, forever. A real account observed 72 identical "credit
# balance is too low" failures accumulate from the competitor scan loop
# alone, retrying the same 10 candidates every 12 hours with zero memory of
# the previous 10 failures. This tracks that state so callers can check
# once and skip straight to their fallback instead of grinding through a
# dozen doomed calls, and so the user gets ONE clear alert instead of
# nothing actionable in a wall of WARNING log lines.
_CREDIT_ERROR_MARKERS = ("credit balance is too low", "insufficient_quota", "billing")


def _load_health() -> dict:
    import state_store
    return state_store.load("anthropic_health", {}, legacy=_HEALTH_FILE)


def _save_health(state: dict) -> None:
    import state_store
    state_store.save("anthropic_health", state)


def record_anthropic_failure(error: object) -> None:
    """
    Call from an Anthropic API exception handler. Only acts on
    account-level failures (credit/billing) — a one-off network blip or
    rate limit is not the same signal and shouldn't trip this. Sends at
    most one Telegram alert per _ALERT_COOLDOWN_HOURS, not one per failure.
    """
    msg = str(error).lower()
    if not any(marker in msg for marker in _CREDIT_ERROR_MARKERS):
        return

    state = _load_health()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    was_already_known = state.get("credit_exhausted", False)
    last_alert = state.get("last_alert_at")
    should_alert = not was_already_known or not last_alert or (
        now - datetime.fromisoformat(last_alert) >= timedelta(hours=_ALERT_COOLDOWN_HOURS)
    )

    state["credit_exhausted"] = True
    state.setdefault("first_failure_at", now.isoformat())
    state["last_failure_at"] = now.isoformat()

    if should_alert:
        state["last_alert_at"] = now.isoformat()
        try:
            import telegram_bot as _tg
            _tg.send(
                "🛑 <b>Anthropic API is not usable right now</b>\n"
                f"{_tg.esc(str(error)[:200])}\n\n"
                "Every AI engine (script, titles, hooks, thumbnails, competitor "
                "analysis) will keep failing and falling back to defaults until "
                "this is fixed. Check console.anthropic.com → Plans & Billing.\n\n"
                "This alert repeats at most once every 12h while the problem persists."
            )
        except Exception:
            pass
        logger.error(f"Anthropic API unusable (credit/billing): {error}")

    _save_health(state)


def record_anthropic_success() -> None:
    """Call after any successful Anthropic response — clears the exhausted flag and alerts once on recovery."""
    state = _load_health()
    if state.get("credit_exhausted"):
        state["credit_exhausted"] = False
        state["recovered_at"] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        _save_health(state)
        try:
            import telegram_bot as _tg
            _tg.send("✅ <b>Anthropic API is working again</b> — credits/billing resolved.")
        except Exception:
            pass
        logger.info("Anthropic API recovered — credit_exhausted flag cleared")


def is_anthropic_known_exhausted() -> bool:
    """
    True if the last known Anthropic failure was a credit/billing issue and
    nothing has succeeded since. Callers should check this before starting
    a multi-call batch (title/hook generation, competitor deep-analysis) and
    skip straight to their fallback instead of attempting calls known to fail.
    """
    return _load_health().get("credit_exhausted", False)


def anthropic_preflight() -> tuple[bool, str]:
    """
    Decide whether the pipeline may start producing videos at all.

    Every video depends on the LLM engines (script, titles, hooks,
    thumbnails, scoring). Producing while the API is unusable used to mean
    paying for TTS/render work on fallback content that then got held or —
    before the gate fix — auto-published unscored. Returns (ok, reason).

    When the account is flagged as exhausted, a 1-token probe call checks
    whether it has recovered (otherwise the flag could never clear, because
    nothing else would call the API).
    """
    from config import ANTHROPIC_API_KEY, CLAUDE_MODEL
    if not ANTHROPIC_API_KEY:
        return False, "ANTHROPIC_API_KEY is not set"
    if not is_anthropic_known_exhausted():
        return True, ""
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        resp = client.messages.create(model=CLAUDE_MODEL, max_tokens=1,
                                      messages=[{"role": "user", "content": "ping"}])
        log_usage("preflight", CLAUDE_MODEL, resp.usage.input_tokens, resp.usage.output_tokens)
        record_anthropic_success()
        return True, ""
    except Exception as exc:
        record_anthropic_failure(exc)
        if is_anthropic_known_exhausted():
            return False, f"Anthropic API unusable (credit/billing): {str(exc)[:200]}"
        # A non-billing error (network blip, rate limit) — let the run try.
        return True, ""


def log_fixed_cost(stage: str, model: str, cost_usd: float, slug: str = "", keyword: str = "") -> None:
    """Record a non-token API cost (e.g. one AI image) so it counts toward the monthly budget."""
    slug = _slug_for(stage, slug)
    _migrate_json_once()
    _insert_entries([{
        "id": str(uuid.uuid4()), "timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
        "slug": slug, "keyword": keyword, "stage": stage, "model": model,
        "input_tokens": 0, "output_tokens": 0, "cost_usd": round(float(cost_usd), 6), "run_id": "",
    }])


def get_all() -> list[dict]:
    return _load()


def get_summary() -> dict:
    entries = _load()
    if not entries:
        return {
            "total_cost_usd":      0.0,
            "total_calls":         0,
            "total_input_tokens":  0,
            "total_output_tokens": 0,
            "this_month_cost_usd": 0.0,
            "this_week_cost_usd":  0.0,
            "avg_cost_per_video":  0.0,
            "by_stage":            {},
            "by_model":            {},
            "unique_videos":       0,
        }

    now          = datetime.now(timezone.utc).replace(tzinfo=None)
    month_prefix = now.strftime("%Y-%m")
    week_cutoff  = (now - timedelta(days=7)).isoformat()

    total_cost   = sum(e["cost_usd"] for e in entries)
    month_cost   = sum(e["cost_usd"] for e in entries if e["timestamp"].startswith(month_prefix))
    week_cost    = sum(e["cost_usd"] for e in entries if e["timestamp"] >= week_cutoff)
    total_input  = sum(e["input_tokens"] for e in entries)
    total_output = sum(e["output_tokens"] for e in entries)

    by_stage: dict[str, float] = {}
    for e in entries:
        by_stage[e["stage"]] = by_stage.get(e["stage"], 0.0) + e["cost_usd"]

    by_model: dict[str, float] = {}
    for e in entries:
        by_model[e["model"]] = by_model.get(e["model"], 0.0) + e["cost_usd"]

    unique_slugs  = len({e["slug"] for e in entries if e["slug"]})
    avg_per_video = total_cost / unique_slugs if unique_slugs else 0.0

    # Cost for each day this month (for mini sparkline)
    daily_this_month: dict[str, float] = {}
    for e in entries:
        if e["timestamp"].startswith(month_prefix):
            day = e["timestamp"][:10]
            daily_this_month[day] = daily_this_month.get(day, 0.0) + e["cost_usd"]

    return {
        "total_cost_usd":      round(total_cost, 4),
        "total_calls":         len(entries),
        "total_input_tokens":  total_input,
        "total_output_tokens": total_output,
        "this_month_cost_usd": round(month_cost, 4),
        "this_week_cost_usd":  round(week_cost, 4),
        "avg_cost_per_video":  round(avg_per_video, 4),
        "by_stage":            {k: round(v, 4) for k, v in by_stage.items()},
        "by_model":            {k: round(v, 4) for k, v in by_model.items()},
        "unique_videos":       unique_slugs,
        "daily_this_month":    {k: round(v, 4) for k, v in sorted(daily_this_month.items())},
    }


def check_budget() -> dict:
    """
    Compares this-month spend against channel_settings.monthly_budget_usd.

    Why this exists
    ----------------
    v1/v2 (and the v3 engines added since) tracked `monthly_budget_usd` as a
    number the dashboard displayed, but nothing ever compared real spend
    against it — it was purely decorative. That became a real risk once the
    v3 pipeline started making 15-25x more API calls per video (Title AI,
    Hook Optimizer, Thumbnail AI, the Recommendation Engine's per-candidate
    LLM judge, the multi-stage Script Intelligence pipeline). This is the
    actual enforcement point: master.py checks it before starting each video
    and refuses to start a new one once the monthly budget is exceeded,
    rather than silently spending past it.

    Returns {"within_budget": bool, "spent": float, "budget": float, "pct_used": float}.
    """
    try:
        import channel_settings
        budget = float(channel_settings.get("monthly_budget_usd", 50.0) or 50.0)
    except Exception:
        budget = 50.0
    spent = get_summary().get("this_month_cost_usd", 0.0)
    pct = round(spent / budget * 100, 1) if budget > 0 else 0.0
    return {"within_budget": spent < budget, "spent": spent, "budget": budget, "pct_used": pct}


def get_per_video() -> list[dict]:
    """Aggregate cost totals per video slug, sorted by cost descending."""
    entries = _load()
    slugs: dict[str, dict[str, Any]] = {}
    for e in entries:
        slug = e["slug"] or "_unknown"
        if slug not in slugs:
            slugs[slug] = {
                "slug":      slug,
                "keyword":   e.get("keyword") or slug.replace("_", " "),
                "total":     0.0,
                "calls":     0,
                "by_stage":  {},
                "latest":    "",
                "estimated": False,
            }
        slugs[slug]["total"]  += e["cost_usd"]
        slugs[slug]["calls"]  += 1
        stage = e["stage"]
        slugs[slug]["by_stage"][stage] = (
            slugs[slug]["by_stage"].get(stage, 0.0) + e["cost_usd"]
        )
        if e["timestamp"] > slugs[slug]["latest"]:
            slugs[slug]["latest"] = e["timestamp"]
        if e.get("estimated"):
            slugs[slug]["estimated"] = True

    result = sorted(slugs.values(), key=lambda x: x["total"], reverse=True)
    for r in result:
        r["total"]    = round(r["total"], 4)
        r["by_stage"] = {k: round(v, 4) for k, v in r["by_stage"].items()}
    return result


def get_daily_totals(days: int = 30) -> list[dict]:
    """Return daily cost totals for last N days, filling missing days with 0."""
    entries = _load()
    cutoff  = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)).date()

    daily: dict[str, float] = {}
    for e in entries:
        try:
            date_str = e["timestamp"][:10]
            if datetime.fromisoformat(date_str).date() >= cutoff:
                daily[date_str] = daily.get(date_str, 0.0) + e["cost_usd"]
        except Exception:
            pass

    result = []
    cur    = cutoff
    today  = datetime.now(timezone.utc).replace(tzinfo=None).date()
    while cur <= today:
        ds = cur.isoformat()
        result.append({"date": ds, "cost_usd": round(daily.get(ds, 0.0), 4)})
        cur += timedelta(days=1)
    return result


# ── Backfill from existing output dirs ────────────────────────────────────────

# Known prompt overhead token counts (constant across all videos)
_SCRIPT_INPUT_OVERHEAD  = 720   # system prompt + user template skeleton (without script body)
_SEO_INPUT_OVERHEAD     = 950   # SEO prompt template + excerpt prefix
_CHARS_PER_TOKEN        = 4.0   # rough average for English text


def backfill_from_outputs(output_dir: Path, model: str = "claude-sonnet-4-6") -> int:
    """
    Estimate and insert cost entries for videos that have no cost log yet.
    Uses file sizes + known prompt overhead to approximate token counts.
    Returns number of new entries inserted.
    """
    existing = _load()
    already_logged: set[str] = set()
    for e in existing:
        if e.get("slug") and not e.get("estimated"):
            already_logged.add(f"{e['slug']}:{e['stage']}")

    new_entries: list[dict] = []

    for d in sorted(output_dir.iterdir()):
        if not d.is_dir():
            continue
        slug = d.name

        # ── Script stage ──────────────────────────────────────────────────────
        script_path = d / "script.txt"
        if script_path.exists() and f"{slug}:script" not in already_logged:
            try:
                script_text  = script_path.read_text(encoding="utf-8")
                output_toks  = max(200, int(len(script_text) / _CHARS_PER_TOKEN))
                input_toks   = _SCRIPT_INPUT_OVERHEAD
                cost         = compute_cost(model, input_toks, output_toks)
                # Use file mtime as approximate timestamp
                mtime = datetime.fromtimestamp(script_path.stat().st_mtime, timezone.utc).replace(tzinfo=None).isoformat()
                keyword = slug.replace("_", " ")
                new_entries.append({
                    "id":            str(uuid.uuid4()),
                    "timestamp":     mtime,
                    "slug":          slug,
                    "keyword":       keyword,
                    "stage":         "script",
                    "model":         model,
                    "input_tokens":  input_toks,
                    "output_tokens": output_toks,
                    "cost_usd":      round(cost, 6),
                    "run_id":        "",
                    "estimated":     True,
                })
            except Exception:
                pass

        # ── SEO stage ─────────────────────────────────────────────────────────
        seo_path = d / "seo.json"
        if seo_path.exists() and f"{slug}:seo" not in already_logged:
            try:
                seo_text    = seo_path.read_text(encoding="utf-8")
                output_toks = max(100, int(len(seo_text) / _CHARS_PER_TOKEN))
                # Input includes first 2000 chars of script as context
                excerpt_len = 0
                if script_path.exists():
                    excerpt_len = min(2000, len(script_path.read_text(encoding="utf-8")))
                input_toks  = _SEO_INPUT_OVERHEAD + int(excerpt_len / _CHARS_PER_TOKEN)
                cost        = compute_cost(model, input_toks, output_toks)
                mtime       = datetime.fromtimestamp(seo_path.stat().st_mtime, timezone.utc).replace(tzinfo=None).isoformat()
                keyword     = slug.replace("_", " ")
                new_entries.append({
                    "id":            str(uuid.uuid4()),
                    "timestamp":     mtime,
                    "slug":          slug,
                    "keyword":       keyword,
                    "stage":         "seo",
                    "model":         model,
                    "input_tokens":  input_toks,
                    "output_tokens": output_toks,
                    "cost_usd":      round(cost, 6),
                    "run_id":        "",
                    "estimated":     True,
                })
            except Exception:
                pass

    if new_entries:
        _insert_entries(new_entries)
        logger.info(f"Backfill: inserted {len(new_entries)} estimated cost entries")

    return len(new_entries)
