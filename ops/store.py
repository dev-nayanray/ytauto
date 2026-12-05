"""
Persistence for the AI Operations Manager, in the shared SQLite database.

Tables (created on first use, so no migration step is needed):
  ops_conversations    one row per chat thread
  ops_messages         the full Claude message history of each thread (content as JSON)
  ops_pending_actions  actions the manager proposed that wait for a human decision
  ops_audit            every tool call the manager made, with its outcome
  ops_reports          generated briefs and reports
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_conversations (
    id          TEXT PRIMARY KEY,
    title       TEXT,
    source      TEXT,              -- dashboard | telegram | scheduler
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ops_messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id  TEXT NOT NULL,
    role             TEXT NOT NULL,   -- user | assistant
    content          TEXT NOT NULL,   -- json: str or list of content blocks
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ops_messages_conv ON ops_messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS ops_pending_actions (
    id               TEXT PRIMARY KEY,
    tool             TEXT NOT NULL,
    params           TEXT NOT NULL,   -- json
    reason           TEXT,
    status           TEXT NOT NULL,   -- pending | approved | denied | executed | failed | expired
    requested_by     TEXT,            -- conversation id or "watchdog" / "scheduler"
    result           TEXT,            -- json
    created_at       TEXT NOT NULL,
    decided_at       TEXT,
    decided_by       TEXT
);
CREATE TABLE IF NOT EXISTS ops_audit (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ts               TEXT NOT NULL,
    actor            TEXT NOT NULL,   -- manager | watchdog | scheduler | human
    tool             TEXT NOT NULL,
    tier             TEXT NOT NULL,
    params           TEXT,
    outcome          TEXT NOT NULL,   -- ok | error | queued | denied
    detail           TEXT,
    conversation_id  TEXT
);
CREATE TABLE IF NOT EXISTS ops_reports (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,        -- daily | weekly | channel | custom
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,        -- markdown
    data        TEXT,                 -- json snapshot the report was written from
    created_at  TEXT NOT NULL
);
"""

_ready: set[str] = set()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_schema() -> None:
    key = str(db.DB_PATH)
    if key in _ready:
        return
    with db.get_conn() as conn:
        conn.executescript(_SCHEMA)
    _ready.add(key)


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _uj(text: Optional[str], default: Any = None) -> Any:
    if text is None:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


# ── Conversations ──────────────────────────────────────────────────────────────

def create_conversation(title: str = "", source: str = "dashboard") -> str:
    ensure_schema()
    cid = uuid.uuid4().hex[:12]
    ts = now()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO ops_conversations (id, title, source, created_at, updated_at) VALUES (?,?,?,?,?)",
                     (cid, title[:120], source, ts, ts))
    return cid


def get_conversation(cid: str) -> Optional[dict]:
    ensure_schema()
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM ops_conversations WHERE id=?", (cid,)).fetchone()
    return dict(row) if row else None


def list_conversations(limit: int = 30) -> list[dict]:
    ensure_schema()
    with db.get_conn() as conn:
        rows = conn.execute("SELECT * FROM ops_conversations ORDER BY updated_at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def rename_conversation(cid: str, title: str) -> None:
    ensure_schema()
    with db.get_conn() as conn:
        conn.execute("UPDATE ops_conversations SET title=? WHERE id=?", (title[:120], cid))


def delete_conversation(cid: str) -> None:
    ensure_schema()
    with db.get_conn() as conn:
        conn.execute("DELETE FROM ops_messages WHERE conversation_id=?", (cid,))
        conn.execute("DELETE FROM ops_conversations WHERE id=?", (cid,))


def append_message(cid: str, role: str, content: Any) -> None:
    ensure_schema()
    ts = now()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO ops_messages (conversation_id, role, content, created_at) VALUES (?,?,?,?)",
                     (cid, role, _j(content), ts))
        conn.execute("UPDATE ops_conversations SET updated_at=? WHERE id=?", (ts, cid))


def get_messages(cid: str) -> list[dict]:
    """The stored Claude history: [{role, content, created_at}] in order."""
    ensure_schema()
    with db.get_conn() as conn:
        rows = conn.execute("SELECT role, content, created_at FROM ops_messages WHERE conversation_id=? ORDER BY id",
                            (cid,)).fetchall()
    return [{"role": r["role"], "content": _uj(r["content"], ""), "created_at": r["created_at"]} for r in rows]


# ── Pending actions ────────────────────────────────────────────────────────────

def create_pending(tool: str, params: dict, reason: str = "", requested_by: str = "") -> dict:
    ensure_schema()
    aid = uuid.uuid4().hex[:10]
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO ops_pending_actions (id, tool, params, reason, status, requested_by, created_at) "
            "VALUES (?,?,?,?,?,?,?)", (aid, tool, _j(params), reason[:500], "pending", requested_by, now()))
    return get_pending(aid)  # type: ignore[return-value]


def _row_to_action(row) -> dict:
    d = dict(row)
    d["params"] = _uj(d.get("params"), {})
    d["result"] = _uj(d.get("result"), None)
    return d


def get_pending(aid: str) -> Optional[dict]:
    ensure_schema()
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM ops_pending_actions WHERE id=?", (aid,)).fetchone()
    return _row_to_action(row) if row else None


def list_actions(status: Optional[str] = "pending", limit: int = 50) -> list[dict]:
    ensure_schema()
    with db.get_conn() as conn:
        if status:
            rows = conn.execute("SELECT * FROM ops_pending_actions WHERE status=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                                (status, limit)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ops_pending_actions ORDER BY created_at DESC, rowid DESC LIMIT ?",
                                (limit,)).fetchall()
    return [_row_to_action(r) for r in rows]


def find_open_action(tool: str, params: dict) -> Optional[dict]:
    """An identical action that is still waiting — so the same request is not queued twice."""
    want = _j(params)
    for a in list_actions("pending", 200):
        if a["tool"] == tool and _j(a["params"]) == want:
            return a
    return None


def set_action_status(aid: str, status: str, result: Any = None, decided_by: str = "") -> None:
    ensure_schema()
    with db.get_conn() as conn:
        if result is None:
            conn.execute("UPDATE ops_pending_actions SET status=?, decided_at=?, decided_by=COALESCE(NULLIF(?,''), decided_by) "
                         "WHERE id=?", (status, now(), decided_by, aid))
        else:
            conn.execute("UPDATE ops_pending_actions SET status=?, result=?, decided_at=?, "
                         "decided_by=COALESCE(NULLIF(?,''), decided_by) WHERE id=?",
                         (status, _j(result), now(), decided_by, aid))


def claim_action(aid: str, decided_by: str) -> bool:
    """Atomically move pending -> approved. False if someone else already decided it."""
    ensure_schema()
    with db.get_conn() as conn:
        cur = conn.execute("UPDATE ops_pending_actions SET status='approved', decided_at=?, decided_by=? "
                           "WHERE id=? AND status='pending'", (now(), decided_by, aid))
        return cur.rowcount == 1


def expire_old_actions(max_age_hours: float = 72) -> int:
    ensure_schema()
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        cur = conn.execute("UPDATE ops_pending_actions SET status='expired', decided_at=? "
                           "WHERE status='pending' AND created_at < ?", (now(), cutoff))
        return cur.rowcount


# ── Audit ──────────────────────────────────────────────────────────────────────

def audit(actor: str, tool: str, tier: str, params: Any, outcome: str, detail: Any = "",
          conversation_id: str = "") -> None:
    ensure_schema()
    det = detail if isinstance(detail, str) else _j(detail)
    with db.get_conn() as conn:
        conn.execute("INSERT INTO ops_audit (ts, actor, tool, tier, params, outcome, detail, conversation_id) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (now(), actor, tool, tier, _j(params), outcome, det[:2000], conversation_id))


def list_audit(limit: int = 100) -> list[dict]:
    ensure_schema()
    with db.get_conn() as conn:
        rows = conn.execute("SELECT * FROM ops_audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["params"] = _uj(d.get("params"), {})
        out.append(d)
    return out


# ── Reports ────────────────────────────────────────────────────────────────────

def save_report(kind: str, title: str, body: str, data: Any = None) -> dict:
    ensure_schema()
    rid = uuid.uuid4().hex[:10]
    with db.get_conn() as conn:
        conn.execute("INSERT INTO ops_reports (id, kind, title, body, data, created_at) VALUES (?,?,?,?,?,?)",
                     (rid, kind, title[:200], body, _j(data) if data is not None else None, now()))
    return get_report(rid)  # type: ignore[return-value]


def get_report(rid: str) -> Optional[dict]:
    ensure_schema()
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM ops_reports WHERE id=?", (rid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["data"] = _uj(d.get("data"), None)
    return d


def list_reports(kind: Optional[str] = None, limit: int = 30) -> list[dict]:
    ensure_schema()
    with db.get_conn() as conn:
        if kind:
            rows = conn.execute("SELECT id, kind, title, created_at FROM ops_reports WHERE kind=? "
                                "ORDER BY created_at DESC, rowid DESC LIMIT ?", (kind, limit)).fetchall()
        else:
            rows = conn.execute("SELECT id, kind, title, created_at FROM ops_reports ORDER BY created_at DESC, rowid DESC LIMIT ?",
                                (limit,)).fetchall()
    return [dict(r) for r in rows]


def latest_report(kind: str) -> Optional[dict]:
    rows = list_reports(kind, 1)
    return get_report(rows[0]["id"]) if rows else None
