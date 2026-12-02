"""The Telegram listener picks up a token saved from Settings and reports why it isn't working."""
import asyncio

import telegram_commands as tc


def test_base_url_follows_live_token(monkeypatch):
    monkeypatch.setattr(tc, "TELEGRAM_BOT_TOKEN", "111:new")
    assert tc._base() == "https://api.telegram.org/bot111:new"


def test_listener_reports_rejected_token(monkeypatch):
    monkeypatch.setattr(tc, "TELEGRAM_BOT_TOKEN", "111:bad")
    monkeypatch.setattr(tc, "_get", lambda method, **kw: {})
    noop = lambda *a, **k: None  # noqa: E731
    asyncio.run(tc.start_listener(noop, noop, noop, noop, noop, noop))
    assert tc.listener_state["running"] is False and "rejected" in tc.listener_state["error"]


def test_listener_without_token_is_disabled(monkeypatch):
    monkeypatch.setattr(tc, "TELEGRAM_BOT_TOKEN", "")
    noop = lambda *a, **k: None  # noqa: E731
    asyncio.run(tc.start_listener(noop, noop, noop, noop, noop, noop))
    assert "not set" in tc.listener_state["error"]
