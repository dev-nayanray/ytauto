"""
Keyword queue — keywords to process in the next pipeline runs.

Stored in the SQLite `keyword_queue` table (data/ytauto.db). A legacy
keywords_queue.json is imported once and renamed to .json.migrated.

Lifecycle (fixes keywords being lost when a run failed):
  peek_keywords(n)        -> look at the next n without removing them
  complete_keyword(kw)    -> remove after the video was produced
  record_failure(kw, err) -> keep it, move it to the back, count the attempt;
                             dropped after MAX_ATTEMPTS failed runs
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import db

logger = logging.getLogger(__name__)

QUEUE_FILE = Path(__file__).parent / "keywords_queue.json"
MAX_ATTEMPTS = 3
_migrated = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _migrate_json_once() -> None:
    global _migrated
    if _migrated:
        return
    _migrated = True
    if not QUEUE_FILE.exists():
        return
    try:
        items = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.error(f"keywords_queue.json unreadable ({exc}) — not migrated, please inspect it")
        return
    with db.get_conn() as conn:
        for it in items:
            kw = (it.get("keyword") or "").strip()
            if kw:
                conn.execute(
                    "INSERT OR IGNORE INTO keyword_queue (keyword, keyword_lc, added_at, added_by) "
                    "VALUES (?,?,?,?)",
                    (kw, kw.lower(), it.get("added_at") or _now(), it.get("added_by") or "user"),
                )
    QUEUE_FILE.rename(QUEUE_FILE.with_suffix(".json.migrated"))
    logger.info(f"Migrated {len(items)} queued keyword(s) from keywords_queue.json into SQLite")


def load_queue() -> list[dict]:
    _migrate_json_once()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT keyword, added_at, added_by, attempts, last_error FROM keyword_queue ORDER BY id"
        ).fetchall()
    return [dict(r) for r in rows]


def add_keywords(keywords: list[str], added_by: str = "user") -> int:
    """Append keywords to the queue, skipping duplicates. Returns count added."""
    _migrate_json_once()
    added = 0
    with db.get_conn() as conn:
        for kw in keywords:
            kw = (kw or "").strip()
            if not kw:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO keyword_queue (keyword, keyword_lc, added_at, added_by) VALUES (?,?,?,?)",
                (kw, kw.lower(), _now(), added_by),
            )
            added += cur.rowcount
    return added


def peek_keywords(n: int) -> list[str]:
    """The next *n* keywords, without removing them."""
    return [item["keyword"] for item in load_queue()[: max(0, n)]]


def complete_keyword(keyword: str) -> bool:
    """Remove a keyword once its video was produced."""
    return remove_keyword(keyword)


def record_failure(keyword: str, error: str = "") -> bool:
    """
    Count a failed attempt. Below MAX_ATTEMPTS the keyword moves to the back
    of the queue (so one bad topic can't block the rest); at MAX_ATTEMPTS it
    is dropped. A keyword not in the queue (e.g. from research) is added.
    Returns True if it is still queued.
    """
    _migrate_json_once()
    kw = (keyword or "").strip()
    with db.get_conn() as conn:
        row = conn.execute("SELECT attempts, added_at, added_by FROM keyword_queue WHERE keyword_lc=?",
                           (kw.lower(),)).fetchone()
        attempts = (row["attempts"] if row else 0) + 1
        conn.execute("DELETE FROM keyword_queue WHERE keyword_lc=?", (kw.lower(),))
        if attempts >= MAX_ATTEMPTS:
            logger.warning(f"Keyword '{kw}' failed {attempts} times — removed from the queue")
            return False
        conn.execute(
            "INSERT INTO keyword_queue (keyword, keyword_lc, added_at, added_by, attempts, last_error) "
            "VALUES (?,?,?,?,?,?)",
            (kw, kw.lower(), row["added_at"] if row else _now(),
             row["added_by"] if row else "retry", attempts, (error or "")[:500]),
        )
    return True


def pop_keywords(n: int) -> list[str]:
    """Remove and return up to n keywords (kept for callers that want the old behaviour)."""
    kws = peek_keywords(n)
    for kw in kws:
        remove_keyword(kw)
    return kws


def remove_keyword(keyword: str) -> bool:
    """Remove one keyword by exact match (case-insensitive). Returns True if removed."""
    _migrate_json_once()
    with db.get_conn() as conn:
        cur = conn.execute("DELETE FROM keyword_queue WHERE keyword_lc=?", ((keyword or "").strip().lower(),))
        return cur.rowcount > 0
