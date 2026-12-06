"""
AI spend guard: turn each paid AI feature on or off, give it a daily spending limit, and stop it
automatically ("pause until tomorrow") when it goes over.

How it works
------------
* Every Claude request in this app goes through the Anthropic SDK. install() wraps the SDK's
  messages.create / stream / parse (normal and beta), so EVERY call is checked here first, wherever it
  comes from - no feature can spend around the switch.
* Which feature is calling is known from the code that makes the call (its file, see _MODULES) or, for
  the shared claude_json helper, from its stage name.
* A feature that is switched off, paused after going over its daily limit, or blocked by the master
  switch gets an AIDisabled error. AIDisabled is an anthropic.APIConnectionError, which every feature
  already handles as "Claude unavailable" and falls back to its non-AI path - nothing crashes.
* Settings are saved in state_store ("ai_guard"); spend comes from the real cost_log.

The cost-tracker's own 1-token preflight is never blocked.
"""
from __future__ import annotations

import contextvars
import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

_BASE = os.path.dirname(os.path.abspath(__file__))
_KEY = "ai_guard"

# feature key -> label, what it is, the cost_log stages it logs under, and whether it runs by itself
FEATURES: dict[str, dict] = {
    "meditation_director": {"label": "Meditation: research, script, SEO, thumbnail pick",
                            "stages": ("meditation_",), "background": False},
    "meditation_vision": {"label": "Meditation: footage beauty check (Vision)",
                          "stages": ("meditation_vision",), "background": False},
    "meditation_music": {"label": "Meditation: AI music + nature sounds (ElevenLabs)",
                         "stages": ("meditation_music", "meditation_sfx"), "background": False},
    "tutorial_planner": {"label": "Tutorial Studio: lesson planner", "stages": ("tutorial_plan",),
                         "background": False},
    "channel_seo_ai": {"label": "Channel SEO (analyze / generate)", "stages": ("channel_seo",),
                       "background": False},
    "ops_manager": {"label": "AI Ops Manager (chat, reports, reviews)", "stages": ("ops_",),
                    "background": False},
    "competitor_intelligence": {"label": "Competitor Intelligence (automatic scans)",
                                "stages": ("competitor_analysis",), "background": True},
    "recommendation_engine": {"label": "Recommendation / topic scoring", "stages": ("recommend_score",),
                              "background": True},
    "growth_intelligence": {"label": "Growth Intelligence questions", "stages": ("growth_intelligence",),
                            "background": True},
    "audience_insights": {"label": "Audience Insight Engine (comments)", "stages": ("audience_insights",),
                          "background": True},
    "auto_reply": {"label": "Comment auto-reply", "stages": ("auto_reply",), "background": True},
    "topic_research": {"label": "Main pipeline: topic research", "stages": ("research",), "background": False},
    "script_intelligence": {"label": "Main pipeline: script", "stages": ("script",), "background": False},
    "title_ai": {"label": "Main pipeline: titles", "stages": ("title_",), "background": False},
    "hook_optimizer": {"label": "Main pipeline: hooks", "stages": ("hook_",), "background": False},
    "thumbnail_ai": {"label": "Main pipeline: thumbnail scoring", "stages": ("thumbnail_score",),
                     "background": False},
    "seo_engine": {"label": "Main pipeline: SEO", "stages": ("seo",), "background": False},
    "visual_engine": {"label": "Main pipeline: visual plan", "stages": ("visual_plan",), "background": False},
    "shorts_script": {"label": "Shorts script", "stages": ("short_script",), "background": False},
}

# Default daily limits (USD) for features that run by themselves, so a background loop can never
# quietly eat the budget. Features you start yourself have no default limit.
DEFAULT_DAILY_CAP = {"competitor_intelligence": 0.25, "recommendation_engine": 0.25,
                     "growth_intelligence": 0.25, "audience_insights": 0.25, "auto_reply": 0.25}

# the file that makes a call -> its feature
_MODULES = {
    "meditation/director.py": "meditation_director", "meditation/thumbnail.py": "meditation_director",
    "meditation/footage.py": "meditation_vision",
    "competitor.py": "competitor_intelligence", "recommend.py": "recommendation_engine",
    "growth_intelligence.py": "growth_intelligence", "audience_insights.py": "audience_insights",
    "auto_reply.py": "auto_reply", "research.py": "topic_research", "script.py": "script_intelligence",
    "titles.py": "title_ai", "hooks.py": "hook_optimizer", "thumb.py": "thumbnail_ai", "seo.py": "seo_engine",
    "visual_planner.py": "visual_engine", "shorts.py": "shorts_script",
}
_ALWAYS_ALLOWED = ("cost_tracker.py", "ai_guard.py")

current_stage: contextvars.ContextVar[str] = contextvars.ContextVar("ai_guard_stage", default="")


def _anthropic_error_base():
    try:
        import anthropic
        return anthropic.APIConnectionError
    except Exception:                               # SDK missing: a plain error is enough
        return RuntimeError


class AIDisabled(_anthropic_error_base()):          # type: ignore[misc]
    """Raised instead of making a Claude request for a feature that may not spend right now."""

    def __init__(self, feature: str, reason: str):
        self.feature, self.reason = feature, reason
        msg = f"AI feature '{feature}' is off: {reason}"
        try:
            import httpx
            super().__init__(message=msg, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
        except Exception:
            Exception.__init__(self, msg)

    def __str__(self) -> str:
        return f"AI feature '{self.feature}' is off: {self.reason}"


# ── settings ────────────────────────────────────────────────────────────────────

def load() -> dict:
    """{"master": bool, "features": {key: {"enabled": bool, "daily_cap_usd": float|None,
    "paused_on": "YYYY-MM-DD"|None}}} with every feature present."""
    try:
        import state_store
        data = state_store.load(_KEY, {}) or {}
    except Exception:
        data = {}
    feats = data.get("features") if isinstance(data.get("features"), dict) else {}
    out = {"master": bool(data.get("master", True)), "features": {}}
    for key in FEATURES:
        f = feats.get(key) if isinstance(feats.get(key), dict) else {}
        cap = f.get("daily_cap_usd", DEFAULT_DAILY_CAP.get(key))
        out["features"][key] = {"enabled": bool(f.get("enabled", True)),
                                "daily_cap_usd": float(cap) if cap not in (None, "") else None,
                                "paused_on": f.get("paused_on")}
    return out


def save(data: dict) -> None:
    import state_store
    state_store.save(_KEY, data)


def set_feature(key: str, enabled: bool | None = None, daily_cap_usd: float | None | str = "keep") -> dict:
    """Switch a feature on/off and/or set its daily limit (None = no limit). Switching on clears a pause."""
    if key not in FEATURES:
        raise ValueError(f"unknown AI feature {key!r}")
    data = load()
    f = data["features"][key]
    if enabled is not None:
        f["enabled"] = bool(enabled)
        if enabled:
            f["paused_on"] = None
    if daily_cap_usd != "keep":
        if daily_cap_usd is not None:
            daily_cap_usd = float(daily_cap_usd)
            if daily_cap_usd < 0:
                raise ValueError("the daily limit cannot be negative")
        f["daily_cap_usd"] = daily_cap_usd
        f["paused_on"] = None
    save(data)
    return data


def set_master(enabled: bool) -> dict:
    data = load()
    data["master"] = bool(enabled)
    save(data)
    return data


# ── spend ───────────────────────────────────────────────────────────────────────

def feature_for_stage(stage: str) -> str | None:
    stage = stage or ""
    best, best_len = None, -1
    for key, meta in FEATURES.items():
        for prefix in meta["stages"]:
            if (stage == prefix or (prefix.endswith("_") and stage.startswith(prefix))
                    or stage.startswith(prefix + "_")) and len(prefix) > best_len:
                best, best_len = key, len(prefix)
    return best


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def spend(days: int = 0) -> dict[str, dict]:
    """{feature: {"today": $, "calls_today": n, "total": $, "calls": n}} from the real cost log
    (UTC days, like the log). Stages that belong to no feature are under "other"."""
    import cost_tracker
    today = _today()
    out: dict[str, dict] = {}
    for e in cost_tracker.get_all():
        key = feature_for_stage(e.get("stage") or "") or "other"
        row = out.setdefault(key, {"today": 0.0, "calls_today": 0, "total": 0.0, "calls": 0, "stages": {}})
        cost = float(e.get("cost_usd") or 0)
        row["total"] += cost
        row["calls"] += 1
        row["stages"][e.get("stage")] = row["stages"].get(e.get("stage"), 0.0) + cost
        if str(e.get("timestamp") or "").startswith(today):
            row["today"] += cost
            row["calls_today"] += 1
    for row in out.values():
        row["today"], row["total"] = round(row["today"], 4), round(row["total"], 4)
        row["stages"] = {k: round(v, 4) for k, v in sorted(row["stages"].items(), key=lambda kv: -kv[1])}
    return out


# ── the check ───────────────────────────────────────────────────────────────────

def check(feature: str | None = None, stage: str = "") -> tuple[bool, str]:
    """(allowed, reason). A feature over its daily limit is paused until tomorrow (and you get one alert)."""
    feature = feature or feature_for_stage(stage)
    data = load()
    if not data["master"]:
        return False, "all paid AI is switched off (master switch)"
    if not feature or feature not in FEATURES:
        return True, "not a tracked feature"
    f = data["features"][feature]
    if not f["enabled"]:
        return False, "switched off on the Costs page"
    today = _today()
    if f.get("paused_on") == today:
        return False, f"paused for today: it went over its ${f['daily_cap_usd']:.2f} daily limit"
    cap = f.get("daily_cap_usd")
    if cap is not None:
        spent = spend().get(feature, {}).get("today", 0.0)
        if spent >= cap:
            f["paused_on"] = today
            try:
                save(data)
            except Exception:
                pass
            _alert(feature, spent, cap)
            return False, f"paused for today: spent ${spent:.2f} of its ${cap:.2f} daily limit"
    return True, "ok"


def _alert(feature: str, spent: float, cap: float) -> None:
    msg = (f"AI spend guard: '{FEATURES[feature]['label']}' spent ${spent:.2f} today (limit ${cap:.2f}) "
           "and is paused until tomorrow. Change it on the Costs page.")
    logger.warning(msg)
    try:
        import telegram_bot as tg
        tg.send("🛑 " + msg)
    except Exception:
        pass


def _caller() -> str:
    """The app file (relative, with /) that made the SDK call."""
    import sys
    frame = sys._getframe(2)
    while frame is not None:
        path = os.path.abspath(frame.f_code.co_filename)
        if path.startswith(_BASE) and "site-packages" not in path and not path.endswith("ai_guard.py"):
            return os.path.relpath(path, _BASE).replace(os.sep, "/")
        frame = frame.f_back
    return ""


def feature_for_caller(rel: str) -> str | None:
    if rel in _MODULES:
        return _MODULES[rel]
    if rel.startswith("ops/") or rel == "web/ops.py":
        return "ops_manager"
    if rel.startswith("tutorial/"):
        return "tutorial_planner"
    return None


def _guard(orig):
    def wrapped(self, *args, **kwargs):
        rel = _caller()
        if not rel.endswith(_ALWAYS_ALLOWED):
            stage = current_stage.get()
            feature = feature_for_stage(stage) if stage else feature_for_caller(rel)
            ok, why = check(feature, stage)
            if not ok:
                logger.info(f"AI call blocked ({feature or rel}): {why}")
                raise AIDisabled(feature or rel or "unknown", why)
        return orig(self, *args, **kwargs)
    wrapped.__ai_guard__ = True
    wrapped.__wrapped__ = orig
    return wrapped


def install() -> bool:
    """Wrap the Anthropic SDK's request methods (once per process). False when the SDK is missing."""
    try:
        from anthropic.resources.beta.messages.messages import Messages as BetaMessages
        from anthropic.resources.messages.messages import Messages
    except Exception:
        return False
    for cls in (Messages, BetaMessages):
        for name in ("create", "stream", "parse"):
            orig = getattr(cls, name, None)
            if orig is not None and not getattr(orig, "__ai_guard__", False):
                setattr(cls, name, _guard(orig))
    return True


def report() -> dict:
    """Everything the Costs page shows: each feature's switch, limit, pause and real spend."""
    data = load()
    sp = spend()
    today = _today()
    rows = []
    for key, meta in FEATURES.items():
        f = data["features"][key]
        s = sp.get(key, {})
        rows.append({"key": key, "label": meta["label"], "background": meta["background"],
                     "enabled": f["enabled"], "daily_cap_usd": f["daily_cap_usd"],
                     "paused": f.get("paused_on") == today,
                     "today": s.get("today", 0.0), "calls_today": s.get("calls_today", 0),
                     "total": s.get("total", 0.0), "calls": s.get("calls", 0), "stages": s.get("stages", {})})
    rows.sort(key=lambda r: -r["total"])
    other = sp.get("other")
    return {"master": data["master"], "features": rows, "other": other,
            "total": round(sum(r["total"] for r in rows) + (other or {}).get("total", 0.0), 4)}
