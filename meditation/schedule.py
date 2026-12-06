"""
Daily meditation schedule: several runs a day, on chosen weekdays, each with its own length and theme.

schedule.json["meditation"] = {
    "enabled": true,
    "upload": true,                       # false = make the videos but don't upload (dry run)
    "slots": [{"time": "02:30", "days": [0..6], "minutes": 90 | null, "theme": "auto" | "rotate" | <key>,
               "custom_theme": ""}],       # days: 0 = Monday ... 6 = Sunday; minutes null = settings default
    "rotation": [<theme keys>],           # the themes "rotate" walks through (empty = every theme)
}

Runs only while the app is open (dashboard or desktop app). A slot that comes due while another video
is still being made waits for it, for up to CATCH_UP_HOURS; after that it is skipped (and logged).
"""
from __future__ import annotations

from datetime import datetime, timedelta

MAX_SLOTS = 6
CATCH_UP_HOURS = 12
ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _time(value) -> str:
    try:
        hh, mm = (int(x) for x in str(value or "").strip()[:5].split(":"))
    except (TypeError, ValueError):
        raise ValueError(f"time must be HH:MM, got {value!r}") from None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"time must be HH:MM, got {value!r}")
    return f"{hh:02d}:{mm:02d}"


def normalize(raw: dict | None, themes: dict | None = None) -> dict:
    """A clean config from what the UI sent or what an older version saved ({"time", "count", "minutes"}).
    Raises ValueError for anything invalid."""
    raw = dict(raw or {})
    if themes is None:
        from meditation.themes import THEMES as themes
    slots_in = raw.get("slots")
    if slots_in is None:                           # the old single daily time, maybe with count > 1
        slots_in = [{"time": raw.get("time") or "02:30", "minutes": raw.get("minutes")}
                    for _ in range(max(1, min(int(raw.get("count") or 1), 3)))]
        for i, sl in enumerate(slots_in[1:], 1):    # old "count" ran videos back to back: space them out
            hh, mm = (int(x) for x in _time(sl["time"]).split(":"))
            sl["time"] = f"{(hh + 4 * i) % 24:02d}:{mm:02d}"
    if not isinstance(slots_in, list):
        raise ValueError("slots must be a list")
    if len(slots_in) > MAX_SLOTS:
        raise ValueError(f"at most {MAX_SLOTS} runs a day")
    slots, seen = [], set()
    for sl in slots_in:
        sl = dict(sl or {})
        t = _time(sl.get("time"))
        if t in seen:
            raise ValueError(f"two runs at {t}")
        seen.add(t)
        days = sorted({int(d) for d in (sl.get("days") if sl.get("days") is not None else ALL_DAYS)})
        if not days or any(d < 0 or d > 6 for d in days):
            raise ValueError("days must be 0 (Mon) to 6 (Sun), at least one")
        minutes = sl.get("minutes")
        if minutes in ("", None):
            minutes = None
        else:
            minutes = float(minutes)
            if not 1 <= minutes <= 720:
                raise ValueError("minutes must be 1-720")
        theme = str(sl.get("theme") or "auto")
        if theme not in ("auto", "rotate") and theme not in themes:
            raise ValueError(f"unknown theme {theme!r}")
        custom = " ".join(str(sl.get("custom_theme") or "").split())[:120]
        slots.append({"time": t, "days": days, "minutes": minutes, "theme": theme, "custom_theme": custom})
    rotation = [k for k in raw.get("rotation") or [] if k in themes]
    return {"enabled": bool(raw.get("enabled")), "upload": bool(raw.get("upload", True)),
            "slots": sorted(slots, key=lambda x: x["time"]), "rotation": rotation}


def _at(day: datetime, t: str) -> datetime:
    hh, mm = (int(x) for x in t.split(":"))
    return day.replace(hour=hh, minute=mm, second=0, microsecond=0)


def slot_key(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M")


def due(cfg: dict, state: dict, now: datetime) -> list[tuple[str, dict]]:
    """Slots that should run now and have not run: [(key, slot)], oldest first. A slot is due from its
    time until CATCH_UP_HOURS later (it waits while another video is being made)."""
    if not cfg.get("enabled"):
        return []
    done = set(state.get("fired") or []) | set(state.get("skipped") or [])
    out = []
    for back in (1, 0):                            # yesterday's late slots can still be in their window
        day = now - timedelta(days=back)
        for sl in cfg.get("slots") or []:
            when = _at(day, sl["time"])
            if when.weekday() in sl["days"] and when <= now <= when + timedelta(hours=CATCH_UP_HOURS) \
                    and slot_key(when) not in done:
                out.append((slot_key(when), sl))
    return sorted(out)


def expired(cfg: dict, state: dict, now: datetime) -> list[str]:
    """Keys of slots whose catch-up window passed without a run (to record as skipped)."""
    if not cfg.get("enabled"):
        return []
    done = set(state.get("fired") or []) | set(state.get("skipped") or [])
    out = []
    since = datetime.fromisoformat(state["enabled_at"]) if state.get("enabled_at") else now - timedelta(days=1)
    for back in (1, 0):
        day = now - timedelta(days=back)
        for sl in cfg.get("slots") or []:
            when = _at(day, sl["time"])
            if when.weekday() in sl["days"] and when >= since \
                    and now > when + timedelta(hours=CATCH_UP_HOURS) and slot_key(when) not in done:
                out.append(slot_key(when))
    return sorted(out)


def next_runs(cfg: dict, now: datetime, n: int = 5) -> list[dict]:
    """The next *n* scheduled runs: [{"at": iso, "time", "day", "minutes", "theme"}]."""
    if not cfg.get("enabled") or not cfg.get("slots"):
        return []
    out = []
    for back in range(0, 8):
        day = now + timedelta(days=back)
        for sl in cfg["slots"]:
            when = _at(day, sl["time"])
            if when > now and when.weekday() in sl["days"]:
                out.append({"at": when.isoformat(timespec="minutes"), "time": sl["time"],
                            "day": DAY_NAMES[when.weekday()], "minutes": sl["minutes"], "theme": sl["theme"]})
    return sorted(out, key=lambda x: x["at"])[:n]


def pick_theme(slot: dict, cfg: dict, state: dict, themes: dict | None = None) -> tuple[str | None, dict]:
    """(theme key or None for "the director chooses", new state). "rotate" walks the rotation list."""
    if themes is None:
        from meditation.themes import THEMES as themes
    theme = slot.get("theme") or "auto"
    if theme == "auto":
        return None, state
    if theme != "rotate":
        return theme, state
    pool = cfg.get("rotation") or [k for k in themes if k != "quran_recitation"]
    i = int(state.get("rotation_index") or 0) % len(pool)
    return pool[i], dict(state, rotation_index=i + 1)


def record(state: dict, key: str, outcome: str, detail: str = "") -> dict:
    """Remember a slot as fired / skipped and keep a short history for the UI."""
    state = dict(state)
    bucket = "skipped" if outcome == "skipped" else "fired"
    state[bucket] = (list(state.get(bucket) or []) + [key])[-200:]
    state["history"] = (list(state.get("history") or []) + [{"slot": key, "outcome": outcome, "detail": detail[:200],
                                                              "at": datetime.now().isoformat(timespec="seconds")}])[-30:]
    return state
