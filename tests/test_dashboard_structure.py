"""Dashboard split (roadmap #1): static name check + route table integrity."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB_FILES = [ROOT / "dashboard.py", *sorted((ROOT / "web").glob("*.py"))]


def test_every_global_name_in_dashboard_modules_is_defined():
    """Catches the classic refactor bug: a helper moved to another module but
    still called by its bare name (NameError only at request time)."""
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "check_names.py"), *map(str, WEB_FILES)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_route_table_is_complete_and_unique():
    pytest.importorskip("fastapi")
    import dashboard
    seen = set()
    for route in dashboard.app.routes:
        methods = getattr(route, "methods", None) or {"WS"}
        for m in methods:
            key = (m, route.path)
            assert key not in seen, f"duplicate route {key}"
            seen.add(key)
    api = {p for _, p in seen if p.startswith("/api/")}
    assert len(api) >= 75          # 86 routes incl. /, /ws, /healthz, static mount
    for must in ("/api/run", "/api/review/{slug}/approve", "/api/health", "/api/videos/states",
                 "/api/bulk/upload-all", "/api/channel-seo/apply", "/api/goals"):
        assert must in api
