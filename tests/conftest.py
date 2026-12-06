"""
Shared pytest fixtures for the ytauto v3 test suite.

All tests that touch db.py use a distinctive slug/source prefix
("pytest_") and the `clean_db` fixture below wipes anything matching that
prefix after each test — the suite must never leave rows behind in the
production data/ytauto.db that dashboard.py and the real pipeline read from.
"""
import os
import sys
from pathlib import Path

# Engines short-circuit to a fallback when ANTHROPIC_API_KEY is empty; tests
# mock every API call, so give them a dummy key BEFORE config is imported.
os.environ["ANTHROPIC_API_KEY"] = "test-dummy-key"
os.environ["AI_GUARD_DISABLED"] = "1"   # tests/test_ai_guard.py installs the spend guard itself
# Never let the developer's real .env leak into tests (real Pexels downloads,
# real Telegram messages…). load_dotenv() doesn't override variables that are
# already present, so blank values here win over .env.
for _name in ("PEXELS_API_KEY", "YOUTUBE_API_KEY", "OPENAI_API_KEY", "STABILITY_API_KEY",
              "ELEVENLABS_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DASHBOARD_TOKEN"):
    os.environ[_name] = ""

sys.path.insert(0, str(Path(__file__).parent.parent))

from unittest import mock
import types

import pytest

# Allow the suite to run where the `anthropic` SDK isn't installed (CI,
# minimal envs): every real call in the code is mocked in tests anyway.
try:
    import anthropic  # noqa: F401
except ImportError:
    _stub = types.ModuleType("anthropic")

    class _NoClient:
        def __init__(self, *a, **k):
            raise RuntimeError("anthropic SDK not installed (test stub)")

    class _APIError(Exception):
        pass

    _stub.Anthropic = _NoClient
    _stub.APIError = _stub.APIStatusError = _stub.BadRequestError = _APIError
    sys.modules["anthropic"] = _stub

import tempfile

import db

TEST_PREFIX = "pytest_"

# Run the whole suite against a throwaway database, never the real
# data/ytauto.db the dashboard and pipeline read from (previously every
# test run wrote into — and modified — the production DB file).
_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="ytauto_test_db_"))
db.DATA_DIR = _TEST_DB_DIR
db.DB_PATH = _TEST_DB_DIR / "ytauto_test.db"
db.init_db()

# Legacy JSON files are migrated into SQLite on first use — point those
# paths at the temp dir so a test run never renames/migrates the real ones.
import cost_tracker as _ct
import keywords_queue as _kq
import research as _research
_ct.COST_LOG_FILE = _TEST_DB_DIR / "cost_log.json"
_kq.QUEUE_FILE = _TEST_DB_DIR / "keywords_queue.json"
_research._USED_KW_FILE = _TEST_DB_DIR / "used_keywords.json"
_ct._HEALTH_FILE = _TEST_DB_DIR / "anthropic_health.json"
import agent_memory as _am
import goals as _goals
import upload as _upload
_am.MEMORY_FILE = _TEST_DB_DIR / "agent_memory.json"
_goals.GOALS_FILE = _TEST_DB_DIR / "goals.json"
_upload._PLAYLIST_CACHE_FILE = _TEST_DB_DIR / "playlist_cache.json"


@pytest.fixture(autouse=True)
def isolate_from_real_anthropic_health():
    """
    cost_tracker.is_anthropic_known_exhausted() reflects real, live account
    state (anthropic_health.json) — if the real account is ever actually
    out of credits while the suite runs, every engine's fail-fast gate
    (titles.py, hooks.py, script.py, etc.) would short-circuit before
    reaching the mocked functions the tests are actually exercising. Tests
    must never depend on real external state; force it False by default so
    the suite is deterministic regardless of production account status. A
    test that specifically wants to exercise the exhausted-path can still
    override this locally with its own mock.patch.
    """
    with mock.patch("cost_tracker.is_anthropic_known_exhausted", return_value=False):
        yield


@pytest.fixture(autouse=True)
def clean_db():
    """Runs after every test — removes any row this suite may have created."""
    yield
    with db.get_conn() as conn:
        conn.execute("DELETE FROM variants WHERE slug LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM videos WHERE slug LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM quality_gate_log WHERE slug LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM ideas WHERE source LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM learnings WHERE scope LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM competitor_videos WHERE channel_id LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM competitor_channels WHERE channel_id LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM embeddings WHERE ref_id LIKE ?", (f"{TEST_PREFIX}%",))
        conn.execute("DELETE FROM prompt_versions WHERE name LIKE ?", (f"{TEST_PREFIX}%",))


@pytest.fixture(autouse=True)
def _plenty_of_disk(monkeypatch):
    """The meditation pipeline refuses to start when the disk is too full; tests use fake space."""
    try:
        import meditation.pipeline as _mp
        monkeypatch.setattr(_mp, "free_gb", lambda path: 1000.0)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _no_live_seo_repair(monkeypatch):
    """The meditation SEO repair asks Claude; tests that want it replace this stand-in themselves."""
    try:
        from meditation import director
    except Exception:
        return
    monkeypatch.setattr(director, "repair_seo", lambda *a, **k: None)
