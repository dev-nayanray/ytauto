"""
Security helpers shared by the dashboard and logging.

* ``RedactingFilter`` masks API keys / tokens in every log record, so a
  failing Google/Telegram/Anthropic call can never write a secret into
  log.txt again (the googleapiclient puts the full request URL, including
  ``key=...``, into its HttpError message).
* ``DashboardAuthMiddleware`` protects every dashboard route.

Dashboard auth rules
--------------------
* ``DASHBOARD_TOKEN`` set in .env  -> every request must carry it, either as
  the ``ytauto_auth`` cookie (set once by opening ``/?token=<value>``) or an
  ``Authorization: Bearer <value>`` header.
* ``DASHBOARD_TOKEN`` not set      -> only loopback clients (127.0.0.1 / ::1)
  are allowed. Anything else (Docker bridge, LAN, internet) gets 403, so a
  deployed container is never open by accident.
"""
from __future__ import annotations

import hmac
import logging
import os
import re

# ── Log redaction ──────────────────────────────────────────────────────────────

_SECRET_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?i)([?&](?:key|api_key|access_token|token)=)[^&\s'\"]+"), r"\1***"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{35}"), "AIza***"),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"), "sk-ant-***"),
    (re.compile(r"bot\d{6,12}:[A-Za-z0-9_\-]{30,}"), "bot***"),
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{35}\b"), "***telegram-token***"),
    (re.compile(r"ya29\.[A-Za-z0-9_\-\.]+"), "ya29.***"),
    (re.compile(r"(?i)(\"?(?:refresh_token|client_secret)\"?\s*[:=]\s*\"?)[^\"\s,}]+"), r"\1***"),
]


def redact(text: str) -> str:
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    """Rewrites each record's final message with secrets masked."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            msg = record.getMessage()
        except Exception:
            return True
        cleaned = redact(msg)
        if cleaned != msg:
            record.msg = cleaned
            record.args = ()
        if record.exc_info and not record.exc_text:
            # Pre-format the traceback so it can be redacted too.
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


# ── Dashboard auth ─────────────────────────────────────────────────────────────

AUTH_COOKIE = "ytauto_auth"
# Liveness probe only — returns {"status": "ok"} and nothing else, so a
# Docker/VPS health check works without the token.
_PUBLIC_PATHS = {"/healthz"}
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _dashboard_token() -> str:
    return os.environ.get("DASHBOARD_TOKEN", "").strip()


def is_authorized(token_presented: str | None, client_host: str | None) -> bool:
    expected = _dashboard_token()
    if expected:
        return bool(token_presented) and hmac.compare_digest(token_presented, expected)
    return (client_host or "") in _LOOPBACK


def _extract_token(headers: dict[str, str], cookies: dict[str, str], query: dict[str, str]) -> str | None:
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    if cookies.get(AUTH_COOKIE):
        return cookies[AUTH_COOKIE]
    return query.get("token")


class DashboardAuthMiddleware:
    """Pure ASGI middleware — covers HTTP routes, static /output files and the /ws websocket."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        if scope["type"] == "http" and scope.get("path") in _PUBLIC_PATHS:
            return await self.app(scope, receive, send)

        from starlette.requests import HTTPConnection
        conn = HTTPConnection(scope)
        client_host = conn.client.host if conn.client else None
        token = _extract_token(dict(conn.headers), dict(conn.cookies), dict(conn.query_params))

        if is_authorized(token, client_host):
            # First visit with ?token= on an HTML page: persist it as an
            # HTTP-only cookie so fetch() and the websocket carry it from now on.
            if (scope["type"] == "http" and conn.query_params.get("token")
                    and _dashboard_token() and scope.get("path") == "/"):
                from starlette.responses import RedirectResponse
                resp = RedirectResponse("/", status_code=303)
                resp.set_cookie(AUTH_COOKIE, token, httponly=True, samesite="strict",
                                max_age=60 * 60 * 24 * 30)
                return await resp(scope, receive, send)
            return await self.app(scope, receive, send)

        if scope["type"] == "websocket":
            from starlette.websockets import WebSocketClose
            return await WebSocketClose(code=1008)(scope, receive, send)

        from starlette.responses import PlainTextResponse
        msg = ("Unauthorized — open /?token=<DASHBOARD_TOKEN> once to sign in."
               if _dashboard_token() else
               "Forbidden — set DASHBOARD_TOKEN in .env to allow non-local access.")
        resp = PlainTextResponse(msg, status_code=401 if _dashboard_token() else 403)
        return await resp(scope, receive, send)
