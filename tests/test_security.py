"""Phase 0 — log redaction and dashboard auth rules."""
import logging

import pytest

import security


FAKE_GOOGLE_KEY = "AIza" + "B" * 35
FAKE_TG_TOKEN = "1234567890:" + "A" * 35


def test_redact_masks_google_key_in_url():
    url = f"https://youtube.googleapis.com/youtube/v3/search?q=x&key={FAKE_GOOGLE_KEY}&alt=json"
    out = security.redact(url)
    assert FAKE_GOOGLE_KEY not in out
    assert "alt=json" in out


def test_redact_masks_bare_keys_and_tokens():
    text = f"key {FAKE_GOOGLE_KEY} anthropic sk-ant-api03-abcdefghijklmnop bot{FAKE_TG_TOKEN}"
    out = security.redact(text)
    assert FAKE_GOOGLE_KEY not in out
    assert "abcdefghijklmnop" not in out
    assert "A" * 35 not in out


def test_filter_redacts_formatted_args(caplog):
    logger = logging.getLogger("pytest_redaction")
    handler = logging.StreamHandler()
    handler.addFilter(security.RedactingFilter())
    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))

    cap = _Capture()
    cap.addFilter(security.RedactingFilter())
    logger.addHandler(cap)
    try:
        logger.warning("request failed: %s", f"...&key={FAKE_GOOGLE_KEY}")
    finally:
        logger.removeHandler(cap)
    assert records and FAKE_GOOGLE_KEY not in records[0]


def test_no_token_configured_allows_only_loopback(monkeypatch):
    monkeypatch.delenv("DASHBOARD_TOKEN", raising=False)
    assert security.is_authorized(None, "127.0.0.1")
    assert security.is_authorized(None, "::1")
    assert not security.is_authorized(None, "172.17.0.1")      # docker bridge
    assert not security.is_authorized("anything", "203.0.113.5")


def test_token_configured_requires_exact_token(monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "s3cret-value")
    assert security.is_authorized("s3cret-value", "203.0.113.5")
    assert not security.is_authorized("wrong", "127.0.0.1")
    assert not security.is_authorized(None, "127.0.0.1")       # loopback alone is no longer enough


def test_middleware_blocks_unauthenticated_requests(monkeypatch):
    starlette = pytest.importorskip("starlette")
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    monkeypatch.setenv("DASHBOARD_TOKEN", "tok123")
    inner = Starlette(routes=[Route("/api/run", lambda r: PlainTextResponse("ok"), methods=["POST"]),
                               Route("/", lambda r: PlainTextResponse("home"))])
    app = security.DashboardAuthMiddleware(inner)
    client = TestClient(app)

    assert client.post("/api/run").status_code == 401
    assert client.post("/api/run", headers={"Authorization": "Bearer tok123"}).status_code == 200
    # ?token= on the home page sets the cookie, then plain requests work
    r = client.get("/?token=tok123", follow_redirects=False)
    assert r.status_code == 303 and security.AUTH_COOKIE in r.cookies
    client.cookies.set(security.AUTH_COOKIE, "tok123")
    assert client.post("/api/run").status_code == 200
