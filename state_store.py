"""
App-managed state documents in SQLite (table kv_state).

Replaces the JSON files the app itself reads-modifies-writes (goals,
milestones, agent memory, playlist cache, Anthropic health, channel SEO).
Those were rewritten in full by the dashboard and the pipeline subprocess
at the same time, so one writer's change silently overwrote the other's.

* load(name, default, legacy=Path)  – first call imports the legacy JSON
  file once (then renames it to *.json.migrated)
* save(name, data)
* update(name, fn, default)         – read-modify-write inside ONE SQLite
  write transaction, so concurrent updates can't be lost

User-edited settings (channel_settings.json, schedule.json,
agent_settings.json) intentionally stay as JSON files you can open and edit.
"""
from __future__ import annotations

import copy
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import db

logger = logging.getLogger(__name__)
_migrated: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _migrate(name: str, legacy: Path | None) -> None:
    key = f"{db.DB_PATH}:{name}"
    if key in _migrated:
        return
    _migrated.add(key)
    if legacy is None or not legacy.exists():
        return
    with db.get_conn() as conn:
        if conn.execute("SELECT 1 FROM kv_state WHERE name=?", (name,)).fetchone():
            return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.error(f"{legacy.name} unreadable ({exc}) — not migrated, please inspect it")
        return
    save(name, data)
    legacy.rename(legacy.with_name(legacy.name + ".migrated"))
    logger.info(f"Migrated {legacy.name} into SQLite (kv_state '{name}')")


def load(name: str, default: Any = None, legacy: Path | None = None) -> Any:
    _migrate(name, legacy)
    try:
        with db.get_conn() as conn:
            row = conn.execute("SELECT data FROM kv_state WHERE name=?", (name,)).fetchone()
    except Exception as exc:
        logger.warning(f"state_store.load({name}) failed: {exc}")
        return copy.deepcopy(default)
    if not row:
        return copy.deepcopy(default)
    try:
        return json.loads(row["data"])
    except Exception:
        return copy.deepcopy(default)


def save(name: str, data: Any) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO kv_state (name, data, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (name, json.dumps(data, ensure_ascii=False, default=str), _now()),
        )


def update(name: str, fn: Callable[[Any], Any], default: Any = None, legacy: Path | None = None) -> Any:
    """Apply *fn* to the current document atomically; returns the new value."""
    _migrate(name, legacy)
    with db.get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT data FROM kv_state WHERE name=?", (name,)).fetchone()
        current = json.loads(row["data"]) if row else copy.deepcopy(default)
        new = fn(current)
        if new is None:
            new = current
        conn.execute(
            "INSERT INTO kv_state (name, data, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (name, json.dumps(new, ensure_ascii=False, default=str), _now()),
        )
    return new
