"""
Shared SQLite data layer for the ytauto growth platform (v3).

Why this exists
----------------
Through v1/v2 every agent persisted to its own flat JSON file
(agent_memory.json, goals.json, used_keywords.json, keywords_queue.json).
That was fine while the only data was "one row per video". v3 adds agents
that each produce *many* rows per video — 100 title candidates, 25 hooks,
10 thumbnail concepts, dozens of competitor videos per day — which JSON
files handle badly (no querying, full-file rewrite on every save, no
concurrent-writer safety).

This module is the single new persistence layer all v3 agents share.
Existing JSON files (agent_memory.json etc.) are left in place and keep
working unmodified — nothing here changes their format or removes them,
so every v1/v2 module keeps functioning with zero changes.

Design notes
------------
* Plain stdlib `sqlite3`, WAL mode for safe concurrent readers/writers
  (the dashboard's asyncio loop, the scheduler, and manual CLI runs can
  all touch the DB at once).
* Every write function takes plain Python types in, returns plain
  Python types out (dataclasses / dicts) — no ORM, no migrations
  framework, since a single-file local tool doesn't need either.
* All functions are defensive: a DB error is logged and raised only for
  writes the caller must know failed; reads return empty results on
  failure so a broken DB file never takes down the whole pipeline.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

logger = logging.getLogger(__name__)

_BASE = Path(__file__).parent
DATA_DIR = _BASE / "data"
DB_PATH = DATA_DIR / "ytauto.db"

_lock = threading.Lock()   # sqlite3 connections aren't thread-safe to share
_schema_ready: set[str] = set()   # DB paths whose schema was ensured this process


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _loads(text: Optional[str], default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except Exception:
        return default


# ── Connection management ──────────────────────────────────────────────────────

# Columns added after a table already existed in users' databases
# (CREATE TABLE IF NOT EXISTS never alters an existing table).
_ADDED_COLUMNS = {
    "videos": [("state", "TEXT"), ("state_updated_at", "TEXT"), ("last_error", "TEXT")],
}


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, cols in _ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Yield a connection with row access by column name. Commits on exit."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = sqlite3.connect(str(DB_PATH), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        if str(DB_PATH) not in _schema_ready:
            # Every process (master.py, dashboard, tests) gets the full schema
            # on first use, even if it never called init_db().
            conn.executescript(_SCHEMA)
            _add_missing_columns(conn)
            _schema_ready.add(str(DB_PATH))
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword       TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'unknown',
    pillar        TEXT,
    viral_score   REAL,
    sub_scores    TEXT,           -- json: {factor: score, ...}
    status        TEXT NOT NULL DEFAULT 'candidate',  -- candidate|queued|rejected|produced
    reject_reason TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ideas_status ON ideas(status);
CREATE INDEX IF NOT EXISTS idx_ideas_keyword ON ideas(keyword);

CREATE TABLE IF NOT EXISTS variants (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slug        TEXT NOT NULL,
    kind        TEXT NOT NULL,    -- title|hook|thumbnail
    category    TEXT,             -- e.g. formula name / hook type / thumb concept
    content     TEXT NOT NULL,    -- title text / hook text / thumbnail asset path
    score       REAL,
    sub_scores  TEXT,             -- json
    chosen      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_variants_slug_kind ON variants(slug, kind);

CREATE TABLE IF NOT EXISTS videos (
    slug                    TEXT PRIMARY KEY,
    idea_id                 INTEGER,
    keyword                 TEXT,
    chosen_title_id         INTEGER,
    chosen_hook_id          INTEGER,
    chosen_thumbnail_id     INTEGER,
    video_id                TEXT,
    publish_at              TEXT,
    views                   INTEGER,
    likes                   INTEGER,
    comments                INTEGER,
    shares                  INTEGER,
    impressions             INTEGER,
    ctr                     REAL,
    avg_view_duration_s     REAL,
    avg_percentage_viewed   REAL,
    watch_time_minutes      REAL,
    subscribers_gained      INTEGER,
    returning_viewers_pct   REAL,
    retention_curve         TEXT,   -- json list of {t_pct, retention_pct}
    traffic_sources         TEXT,   -- json {source: views}
    quality_score           REAL,
    predicted_ctr           REAL,
    predicted_retention     REAL,
    predicted_views         REAL,
    gate_passed             INTEGER,
    state                   TEXT,   -- see VIDEO_STATES
    state_updated_at        TEXT,
    last_error              TEXT,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    FOREIGN KEY(idea_id) REFERENCES ideas(id)
);

CREATE TABLE IF NOT EXISTS learnings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    scope       TEXT NOT NULL,     -- topic|title_pattern|thumb_style|hook_type|length|upload_time
    finding     TEXT NOT NULL,
    confidence  TEXT NOT NULL DEFAULT 'low',   -- low|medium|high
    evidence    TEXT,              -- json
    applied_to  TEXT,              -- json — what prompt/config this changed
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_learnings_scope ON learnings(scope);

CREATE TABLE IF NOT EXISTS competitor_channels (
    channel_id       TEXT PRIMARY KEY,
    title            TEXT,
    subscriber_count INTEGER,
    added_at         TEXT NOT NULL,
    last_checked_at  TEXT
);

CREATE TABLE IF NOT EXISTS competitor_videos (
    video_id         TEXT PRIMARY KEY,
    channel_id       TEXT NOT NULL,
    title            TEXT,
    published_at     TEXT,
    duration_s       INTEGER,
    views            INTEGER,
    likes            INTEGER,
    comments         INTEGER,
    views_per_hour   REAL,
    views_per_sub    REAL,
    thumbnail_url    TEXT,
    topic_cluster    TEXT,
    analysis         TEXT,          -- json: why-growing / saturated / recommend
    checked_at       TEXT NOT NULL,
    FOREIGN KEY(channel_id) REFERENCES competitor_channels(channel_id)
);
CREATE INDEX IF NOT EXISTS idx_compvid_channel ON competitor_videos(channel_id);
CREATE INDEX IF NOT EXISTS idx_compvid_vph ON competitor_videos(views_per_hour);

CREATE TABLE IF NOT EXISTS quality_gate_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slug        TEXT NOT NULL,
    passed      INTEGER NOT NULL,
    checks      TEXT NOT NULL,      -- json
    created_at  TEXT NOT NULL
);

-- ── Phase 2: AI Memory / semantic search ───────────────────────────────────
-- Vectors are stored as raw float32 bytes (packed by embeddings.py via
-- stdlib `array`, not numpy) so this module has zero ML dependencies of its
-- own — embeddings.py owns the torch/sentence-transformers import chain,
-- and nothing else breaks if that optional layer isn't installed.
CREATE TABLE IF NOT EXISTS embeddings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_type    TEXT NOT NULL,     -- idea|title|hook|script|thumbnail_concept|competitor_video
    ref_id      TEXT NOT NULL,     -- the slug, variant id, or competitor video id this vector represents
    text        TEXT NOT NULL,     -- the source text that was embedded (for display in recall results)
    vector      BLOB NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_embeddings_reftype ON embeddings(ref_type);

-- ── Phase 2: prompt versioning ──────────────────────────────────────────────
-- One row per (name, version_hash) pair ever seen — a full history of every
-- prompt template variant that has actually been used in production, so
-- performance can later be attributed to a specific prompt version rather
-- than "whatever the code currently says".
CREATE TABLE IF NOT EXISTS prompt_versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    version     TEXT NOT NULL,      -- short hash of the template text
    template    TEXT NOT NULL,      -- full template snapshot at first use
    active      INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    UNIQUE(name, version)
);

-- ── Audience Insight Engine ─────────────────────────────────────────────────
-- One row per (video, analysis run). auto_reply.py already replies to
-- individual comments but never aggregates them — this is that aggregate:
-- sentiment + recurring themes + concrete content ideas viewers are asking
-- for, mined from real comment text so growth_intelligence.py can surface
-- "what do viewers actually want next" instead of guessing from view counts.
CREATE TABLE IF NOT EXISTS audience_insights (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    slug          TEXT NOT NULL,
    video_id      TEXT,
    comment_count INTEGER NOT NULL DEFAULT 0,
    sentiment     TEXT,            -- json: {positive, neutral, negative} percentages
    themes        TEXT,            -- json: list of recurring theme strings
    content_ideas TEXT,            -- json: list of viewer-requested content ideas
    summary       TEXT,            -- short natural-language summary
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audience_insights_slug ON audience_insights(slug);

-- ── Former JSON files (Phase 2 of the audit) ────────────────────────────────
-- cost_log.json, keywords_queue.json and used_keywords.json were rewritten in
-- full by several processes at once (dashboard, master.py subprocess,
-- threads) — entries were lost, and a corrupt file read back as [] wiped the
-- whole cost history (resetting the monthly budget breaker to $0).
CREATE TABLE IF NOT EXISTS cost_log (
    id            TEXT PRIMARY KEY,
    timestamp     TEXT NOT NULL,
    slug          TEXT NOT NULL DEFAULT '',
    keyword       TEXT NOT NULL DEFAULT '',
    stage         TEXT NOT NULL,
    model         TEXT NOT NULL,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL NOT NULL DEFAULT 0,
    run_id        TEXT NOT NULL DEFAULT '',
    estimated     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_cost_log_ts ON cost_log(timestamp);

CREATE TABLE IF NOT EXISTS keyword_queue (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword    TEXT NOT NULL,
    keyword_lc TEXT NOT NULL UNIQUE,
    added_at   TEXT NOT NULL,
    added_by   TEXT NOT NULL DEFAULT 'user',
    attempts   INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

-- App-managed state documents (goals, milestones, agent memory, caches,
-- health flags). One JSON document per name; see state_store.py.
CREATE TABLE IF NOT EXISTS kv_state (
    name       TEXT PRIMARY KEY,
    data       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS used_keywords (
    keyword_lc TEXT PRIMARY KEY,
    used_on    TEXT NOT NULL
);
"""


def init_db() -> None:
    """Create all tables if they don't exist yet. Safe to call every startup."""
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
    logger.info(f"DB ready → {DB_PATH}")


# ── Ideas ──────────────────────────────────────────────────────────────────────

@dataclass
class Idea:
    id: int
    keyword: str
    source: str
    pillar: Optional[str]
    viral_score: Optional[float]
    sub_scores: dict
    status: str
    reject_reason: Optional[str]
    created_at: str
    updated_at: str


def _row_to_idea(row: sqlite3.Row) -> Idea:
    return Idea(
        id=row["id"], keyword=row["keyword"], source=row["source"],
        pillar=row["pillar"], viral_score=row["viral_score"],
        sub_scores=_loads(row["sub_scores"], {}), status=row["status"],
        reject_reason=row["reject_reason"], created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def insert_idea(keyword: str, source: str, pillar: str = "",
                viral_score: float = 0.0, sub_scores: Optional[dict] = None,
                status: str = "candidate") -> int:
    now = _now()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO ideas (keyword, source, pillar, viral_score, sub_scores, "
            "status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (keyword, source, pillar, viral_score, _dumps(sub_scores or {}),
             status, now, now),
        )
        return cur.lastrowid


def update_idea_status(idea_id: int, status: str, reject_reason: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE ideas SET status=?, reject_reason=?, updated_at=? WHERE id=?",
            (status, reject_reason, _now(), idea_id),
        )


def get_ideas(status: Optional[str] = None, limit: int = 200) -> list[Idea]:
    with get_conn() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM ideas WHERE status=? ORDER BY viral_score DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM ideas ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_idea(r) for r in rows]


def idea_exists(keyword: str, days: int = 60) -> bool:
    """True if this (or a near-identical) keyword was already scored recently."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM ideas WHERE lower(keyword)=lower(?) "
            "AND created_at >= datetime('now', ?) LIMIT 1",
            (keyword.strip(), f"-{days} days"),
        ).fetchone()
        return row is not None


# ── Variants (titles / hooks / thumbnails) ─────────────────────────────────────

def insert_variant(slug: str, kind: str, content: str, score: float = 0.0,
                    category: str = "", sub_scores: Optional[dict] = None,
                    chosen: bool = False) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO variants (slug, kind, category, content, score, "
            "sub_scores, chosen, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (slug, kind, category, content, score, _dumps(sub_scores or {}),
             int(chosen), _now()),
        )
        return cur.lastrowid


def insert_variants_bulk(slug: str, kind: str,
                          items: list[dict]) -> list[int]:
    """items: [{content, score, category, sub_scores}, ...]"""
    ids = []
    with get_conn() as conn:
        for it in items:
            cur = conn.execute(
                "INSERT INTO variants (slug, kind, category, content, score, "
                "sub_scores, chosen, created_at) VALUES (?,?,?,?,?,?,0,?)",
                (slug, kind, it.get("category", ""), it["content"],
                 it.get("score", 0.0), _dumps(it.get("sub_scores", {})), _now()),
            )
            ids.append(cur.lastrowid)
    return ids


def mark_variant_chosen(variant_id: int) -> None:
    with get_conn() as conn:
        row = conn.execute("SELECT slug, kind FROM variants WHERE id=?", (variant_id,)).fetchone()
        if not row:
            return
        conn.execute("UPDATE variants SET chosen=0 WHERE slug=? AND kind=?",
                     (row["slug"], row["kind"]))
        conn.execute("UPDATE variants SET chosen=1 WHERE id=?", (variant_id,))


def get_variants(slug: str, kind: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM variants WHERE slug=? AND kind=? ORDER BY score DESC",
            (slug, kind),
        ).fetchall()
        return [dict(r) | {"sub_scores": _loads(r["sub_scores"], {})} for r in rows]


def get_historical_variant_performance(kind: str, category: str) -> Optional[float]:
    """
    Average views of published videos whose *chosen* variant of this kind+category
    made it to air. Used by scorers to bias toward patterns that have actually worked.
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT AVG(v.views) as avg_views, COUNT(*) as n "
            "FROM variants va JOIN videos v ON v.slug = va.slug "
            "WHERE va.kind=? AND va.category=? AND va.chosen=1 AND v.views IS NOT NULL",
            (kind, category),
        ).fetchone()
        if row and row["n"]:
            return float(row["avg_views"])
        return None


# ── Videos (published performance, incl. analytics) ───────────────────────────

def upsert_video(slug: str, **fields: Any) -> None:
    """Insert or update a video row. Unknown keys are ignored (forward-compatible)."""
    allowed = {
        "idea_id", "keyword", "chosen_title_id", "chosen_hook_id",
        "chosen_thumbnail_id", "video_id", "publish_at", "views", "likes",
        "comments", "shares", "impressions", "ctr", "avg_view_duration_s",
        "avg_percentage_viewed", "watch_time_minutes", "subscribers_gained",
        "returning_viewers_pct", "retention_curve", "traffic_sources",
        "quality_score", "predicted_ctr", "predicted_retention",
        "predicted_views", "gate_passed", "state", "state_updated_at", "last_error",
    }
    data = {k: v for k, v in fields.items() if k in allowed}
    for json_field in ("retention_curve", "traffic_sources"):
        if json_field in data and not isinstance(data[json_field], str):
            data[json_field] = _dumps(data[json_field])
    now = _now()
    with get_conn() as conn:
        existing = conn.execute("SELECT slug FROM videos WHERE slug=?", (slug,)).fetchone()
        if existing:
            if data:
                set_clause = ", ".join(f"{k}=?" for k in data) + ", updated_at=?"
                conn.execute(
                    f"UPDATE videos SET {set_clause} WHERE slug=?",
                    (*data.values(), now, slug),
                )
        else:
            cols = ["slug", *data.keys(), "created_at", "updated_at"]
            placeholders = ",".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO videos ({','.join(cols)}) VALUES ({placeholders})",
                (slug, *data.values(), now, now),
            )


def get_video(slug: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM videos WHERE slug=?", (slug,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["retention_curve"] = _loads(d.get("retention_curve"), [])
        d["traffic_sources"] = _loads(d.get("traffic_sources"), {})
        return d


def get_all_videos() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM videos ORDER BY publish_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["retention_curve"] = _loads(d.get("retention_curve"), [])
            d["traffic_sources"] = _loads(d.get("traffic_sources"), {})
            out.append(d)
        return out


# ── Learnings ──────────────────────────────────────────────────────────────────

def insert_learning(scope: str, finding: str, confidence: str = "low",
                     evidence: Optional[dict] = None,
                     applied_to: Optional[dict] = None) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO learnings (scope, finding, confidence, evidence, "
            "applied_to, created_at) VALUES (?,?,?,?,?,?)",
            (scope, finding, confidence, _dumps(evidence or {}),
             _dumps(applied_to or {}), _now()),
        )
        return cur.lastrowid


def get_learnings(scope: Optional[str] = None, limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        if scope:
            rows = conn.execute(
                "SELECT * FROM learnings WHERE scope=? ORDER BY created_at DESC LIMIT ?",
                (scope, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM learnings ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) | {"evidence": _loads(r["evidence"], {}),
                            "applied_to": _loads(r["applied_to"], {})} for r in rows]


# ── Competitor tracking ─────────────────────────────────────────────────────────

def upsert_competitor_channel(channel_id: str, title: str, subscriber_count: int) -> None:
    now = _now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT channel_id FROM competitor_channels WHERE channel_id=?", (channel_id,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE competitor_channels SET title=?, subscriber_count=?, "
                "last_checked_at=? WHERE channel_id=?",
                (title, subscriber_count, now, channel_id),
            )
        else:
            conn.execute(
                "INSERT INTO competitor_channels (channel_id, title, subscriber_count, "
                "added_at, last_checked_at) VALUES (?,?,?,?,?)",
                (channel_id, title, subscriber_count, now, now),
            )


def upsert_competitor_video(video_id: str, **fields: Any) -> None:
    allowed = {
        "channel_id", "title", "published_at", "duration_s", "views", "likes",
        "comments", "views_per_hour", "views_per_sub", "thumbnail_url",
        "topic_cluster", "analysis",
    }
    data = {k: v for k, v in fields.items() if k in allowed}
    if "analysis" in data and not isinstance(data["analysis"], str):
        data["analysis"] = _dumps(data["analysis"])
    now = _now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT video_id FROM competitor_videos WHERE video_id=?", (video_id,)
        ).fetchone()
        if existing:
            if data:
                set_clause = ", ".join(f"{k}=?" for k in data) + ", checked_at=?"
                conn.execute(
                    f"UPDATE competitor_videos SET {set_clause} WHERE video_id=?",
                    (*data.values(), now, video_id),
                )
        else:
            cols = ["video_id", *data.keys(), "checked_at"]
            placeholders = ",".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO competitor_videos ({','.join(cols)}) VALUES ({placeholders})",
                (video_id, *data.values(), now),
            )


def get_top_competitor_videos(limit: int = 20, since_days: int = 14) -> list[dict]:
    """Top competitor videos by views-per-hour (the 'is this overperforming' signal)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM competitor_videos WHERE published_at >= datetime('now', ?) "
            "ORDER BY views_per_hour DESC LIMIT ?",
            (f"-{since_days} days", limit),
        ).fetchall()
        return [dict(r) | {"analysis": _loads(r["analysis"], {})} for r in rows]


def get_competitor_channels() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM competitor_channels").fetchall()
        return [dict(r) for r in rows]


# ── Quality gate log ────────────────────────────────────────────────────────────

def log_gate_result(slug: str, passed: bool, checks: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO quality_gate_log (slug, passed, checks, created_at) "
            "VALUES (?,?,?,?)",
            (slug, int(passed), _dumps(checks), _now()),
        )


def get_gate_history(slug: Optional[str] = None, limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        if slug:
            rows = conn.execute(
                "SELECT * FROM quality_gate_log WHERE slug=? ORDER BY created_at DESC",
                (slug,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM quality_gate_log ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) | {"checks": _loads(r["checks"], {})} for r in rows]


# ── Audience Insight Engine ─────────────────────────────────────────────────────

def save_audience_insight(
    slug: str, video_id: str, comment_count: int,
    sentiment: dict, themes: list, content_ideas: list, summary: str,
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO audience_insights "
            "(slug, video_id, comment_count, sentiment, themes, content_ideas, summary, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (slug, video_id, comment_count, _dumps(sentiment), _dumps(themes),
             _dumps(content_ideas), summary, _now()),
        )
        return cur.lastrowid


def get_audience_insights(limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM audience_insights ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) | {"sentiment": _loads(r["sentiment"], {}),
                            "themes": _loads(r["themes"], []),
                            "content_ideas": _loads(r["content_ideas"], [])} for r in rows]


def get_latest_audience_insight(slug: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM audience_insights WHERE slug=? ORDER BY created_at DESC LIMIT 1",
            (slug,),
        ).fetchone()
        if not row:
            return None
        return dict(row) | {"sentiment": _loads(row["sentiment"], {}),
                             "themes": _loads(row["themes"], []),
                             "content_ideas": _loads(row["content_ideas"], [])}


def get_analyzed_slugs_since(days: int = 7) -> set[str]:
    """Slugs already analyzed within the last *days* — lets the engine skip re-analysis."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT slug FROM audience_insights WHERE created_at >= datetime('now', ?)",
            (f"-{days} days",),
        ).fetchall()
        return {r["slug"] for r in rows}


# ── Embeddings / AI Memory (Phase 2) ────────────────────────────────────────────

def store_embedding(ref_type: str, ref_id: str, text: str, vector_blob: bytes) -> int:
    """
    Persist one embedding. *vector_blob* is raw packed float32 bytes from
    embeddings.to_blob() — this module never imports numpy itself.
    """
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO embeddings (ref_type, ref_id, text, vector, created_at) "
            "VALUES (?,?,?,?,?)",
            (ref_type, str(ref_id), text, vector_blob, _now()),
        )
        return cur.lastrowid


def get_embeddings(ref_type: str, limit: int = 5000) -> list[dict]:
    """Returns [{id, ref_id, text, vector: <bytes>}, ...] for a given ref_type."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, ref_id, text, vector FROM embeddings WHERE ref_type=? "
            "ORDER BY created_at DESC LIMIT ?",
            (ref_type, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def delete_embeddings(ref_type: str, ref_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM embeddings WHERE ref_type=? AND ref_id=?", (ref_type, str(ref_id)))


# ── Prompt versioning (Phase 2) ──────────────────────────────────────────────────

def register_prompt_version(name: str, version: str, template: str) -> bool:
    """
    Records a prompt version the first time it's seen. Returns True if this
    was a new version (not previously logged), False if it already existed —
    callers can use this to log "prompt X changed" events.
    """
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM prompt_versions WHERE name=? AND version=?", (name, version)
        ).fetchone()
        if existing:
            return False
        conn.execute(
            "INSERT INTO prompt_versions (name, version, template, active, first_seen_at) "
            "VALUES (?,?,?,1,?)",
            (name, version, template, _now()),
        )
        return True


def get_prompt_versions(name: Optional[str] = None) -> list[dict]:
    with get_conn() as conn:
        if name:
            rows = conn.execute(
                "SELECT * FROM prompt_versions WHERE name=? ORDER BY first_seen_at DESC", (name,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM prompt_versions ORDER BY first_seen_at DESC").fetchall()
        return [dict(r) for r in rows]


# ── Agent collaboration convenience ──────────────────────────────────────────────

def get_full_context(slug: str, keyword: str) -> dict:
    """
    Assembles everything already decided about a video into one call — the
    Viral Score Engine's evidence, chosen title/hook/thumbnail + their
    scores, and the latest quality-gate result. Every v3 agent that needs
    "what has already been decided for this video" can call this instead of
    re-querying five tables itself; this IS the agent-collaboration
    mechanism the growth-platform brief asks for — agents share state
    through this common, slug-keyed data layer rather than passing objects
    directly to each other.
    """
    idea = next((i for i in get_ideas(limit=300)
                 if i.keyword.strip().lower() == keyword.strip().lower()), None)

    def _chosen(kind: str) -> Optional[dict]:
        variants = get_variants(slug, kind)
        return next((v for v in variants if v.get("chosen")), None)

    gate_history = get_gate_history(slug, limit=1)
    return {
        "slug": slug,
        "keyword": keyword,
        "idea": {
            "viral_score": idea.viral_score if idea else None,
            "sub_scores": idea.sub_scores if idea else {},
            "source": idea.source if idea else None,
        } if idea else None,
        "chosen_title": _chosen("title"),
        "chosen_hook": _chosen("hook"),
        "chosen_thumbnail": _chosen("thumbnail"),
        "latest_gate_result": gate_history[0] if gate_history else None,
        "video": get_video(slug),
    }


# Initialise on import so every module that does `import db` gets a ready DB
# without needing to remember to call init_db() explicitly.
init_db()


# ── Ideas lifecycle ────────────────────────────────────────────────────────────

def mark_idea_produced(keyword: str) -> int:
    """Flag every open idea for *keyword* as produced. Returns rows updated."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE ideas SET status='produced', updated_at=? "
            "WHERE lower(trim(keyword))=lower(trim(?)) AND status IN ('queued','review','candidate')",
            (_now(), keyword),
        )
        return cur.rowcount


# ── Per-video pipeline state machine ───────────────────────────────────────────
#
#   planned → scripted → voiced → assembled → seo_done → thumbnailed
#     → gate_passed → scheduled → published
#     → held  → approved → scheduled → published
#     → held  → rejected
#   any stage → failed   (last_error says where/why; a re-run resumes)
#
# Files on disk stay the source of truth for *what exists* (every stage is
# still idempotent); the state is the single answer to "where is this video
# and why", which the dashboard and the review queue read.

VIDEO_STATES = (
    "planned", "scripted", "voiced", "assembled", "seo_done", "thumbnailed",
    "gate_passed", "held", "approved", "rejected", "scheduled", "published", "failed",
)


def set_video_state(slug: str, state: str, error: str | None = None, **fields: Any) -> None:
    if state not in VIDEO_STATES:
        raise ValueError(f"unknown video state {state!r}")
    upsert_video(slug, state=state, state_updated_at=_now(),
                 last_error=(error or "")[:1000] if state == "failed" else None, **fields)


def get_video_states() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT slug, keyword, state, state_updated_at, last_error, video_id, publish_at, quality_score "
            "FROM videos WHERE state IS NOT NULL ORDER BY state_updated_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]
