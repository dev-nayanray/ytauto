"""
Settings of the AI Operations Manager (kv_state document "ops_settings").

Autonomy levels
  observe   read-only: the manager can look and report, never act
  suggest   it may propose actions (they wait for approval), never runs one itself
  approve   (default) safe actions run by themselves; everything else waits for approval
  autopilot like "approve", and approved-tier actions that the user has allow-listed run by themselves
"""
from __future__ import annotations

import copy
import re
from typing import Any

import state_store

AUTONOMY_LEVELS = ("observe", "suggest", "approve", "autopilot")

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "autonomy": "approve",
    "model": "claude-opus-5-5",
    "effort": "medium",
    "max_tool_rounds": 12,
    # Monthly spend (USD) the manager itself may use; separate from the pipeline budget.
    "monthly_budget_usd": 15.0,
    "daily_brief": {"enabled": True, "time": "08:00"},
    "weekly_report": {"enabled": True, "weekday": 0, "time": "09:00"},   # 0 = Monday
    "watchdog": {"enabled": True, "interval_minutes": 30, "auto_fix": True},
    "notify_telegram": True,
    # Approval-tier tools that may run without asking when autonomy == "autopilot".
    "autopilot_allow": [],
    "persona_name": "Rafi",
    "owner_name": "",
    "pending_expiry_hours": 72,
    # Voice chat (ops/voice.py). Providers run server-side; keys never reach the browser.
    "voice": {"enabled": True, "stt": "auto", "tts": "auto", "whisper_model": "base", "language": "auto",
              "tts_voice": "en-US-AvaMultilingualNeural", "tts_voice_bn": "bn-BD-NabanitaNeural",
              "tts_rate": "+0%", "openai_voice": "alloy", "elevenlabs_voice_id": "",
              "auto_speak": True, "live_captions": True, "min_confidence": 0.55},
}

_NAME = "ops_settings"


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    return _merge(DEFAULTS, state_store.load(_NAME, default={}) or {})


def save(updates: dict) -> dict:
    current = state_store.load(_NAME, default={}) or {}
    merged = _merge(current, updates or {})
    problems = validate(_merge(DEFAULTS, merged))
    if problems:
        raise ValueError("; ".join(problems))
    state_store.save(_NAME, merged)
    return load()


def validate(s: dict) -> list[str]:
    problems = []
    if s.get("autonomy") not in AUTONOMY_LEVELS:
        problems.append(f"autonomy must be one of {', '.join(AUTONOMY_LEVELS)}")
    if s.get("effort") not in ("low", "medium", "high", "xhigh", "max"):
        problems.append("effort must be low, medium, high, xhigh or max")
    try:
        if float(s.get("monthly_budget_usd", 0)) < 0:
            problems.append("monthly_budget_usd must be >= 0")
    except (TypeError, ValueError):
        problems.append("monthly_budget_usd must be a number")
    for key in ("daily_brief", "weekly_report"):
        t = str((s.get(key) or {}).get("time", ""))
        if not _valid_hhmm(t):
            problems.append(f"{key}.time must be HH:MM")
    try:
        if not 5 <= int((s.get("watchdog") or {}).get("interval_minutes", 30)) <= 1440:
            problems.append("watchdog.interval_minutes must be 5-1440")
    except (TypeError, ValueError):
        problems.append("watchdog.interval_minutes must be a number")
    v = s.get("voice") or {}
    if v.get("stt") not in ("auto", "whisper_local", "openai"):
        problems.append("voice.stt must be auto, whisper_local or openai")
    if v.get("tts") not in ("auto", "edge", "elevenlabs", "openai"):
        problems.append("voice.tts must be auto, edge, elevenlabs or openai")
    if v.get("whisper_model") not in ("tiny", "base", "small", "medium"):
        problems.append("voice.whisper_model must be tiny, base, small or medium")
    try:
        if not 0 <= float(v.get("min_confidence", 0.55)) <= 1:
            problems.append("voice.min_confidence must be between 0 and 1")
    except (TypeError, ValueError):
        problems.append("voice.min_confidence must be a number")
    if not re.fullmatch(r"[+-]\d{1,2}%", str(v.get("tts_rate", "+0%"))):
        problems.append("voice.tts_rate looks like +0% or -10%")
    return problems


def _valid_hhmm(t: str) -> bool:
    try:
        h, m = t.split(":")
        return 0 <= int(h) < 24 and 0 <= int(m) < 60
    except (ValueError, AttributeError):
        return False
