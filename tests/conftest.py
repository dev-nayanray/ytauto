"""
Shared pytest fixtures for the ytauto v3 test suite.

All tests that touch db.py use a distinctive slug/source prefix
("pytest_") and the `clean_db` fixture below wipes anything matching that
prefix after each test — the suite must never leave rows behind in the
production data/ytauto.db that dashboard.py and the real pipeline read from.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

import db

TEST_PREFIX = "pytest_"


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
