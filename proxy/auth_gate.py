"""Optional authentication gate for the (otherwise unauthenticated) proxy API.

The proxy deliberately ships without auth of its own — it exists to hand out
pooled upstream keys, and local tooling (the Hermes plugin, the dashboard,
the ``atlas`` CLI) talks to it over loopback without credentials.

That makes the bind address the security boundary. The code default for
``LISTEN_HOST`` is now ``127.0.0.1`` (see proxy/config.py), so a bare
``python -m proxy.main`` is loopback-only. When an operator *deliberately*
binds wider (``LISTEN_HOST=0.0.0.0`` or a LAN IP — e.g. because client
harnesses reach the proxy over the LAN) they should set ``ATLAS_API_TOKEN``:
this middleware then requires that token from every non-loopback client,
while loopback clients keep working untouched. No local functionality
changes; only unauthenticated LAN access disappears.

The token is accepted as:
  - ``Authorization: Bearer *** (the OpenAI-standard form that clients
    such as Codex / Claude Code / OpenWebUI already send when a base_url
    is configured — the proxy ignores the client key itself, so there is
    no clash with the pool)
  - ``X-Atlas-Token: <token>``
  - ``?access_token=***(query fallback for clients that cannot set headers)

Pure-ASGI, mirroring ``request_logger.RequestLoggingMiddleware``: no
BaseHTTP middleware dependency and it never raises — a gate bug must not
break the data plane.
"""

from __future__ import annotations

import hmac
import json
import logging
from typing import Any
from urllib.parse import parse_qs

log = logging.getLogger("proxy.auth_gate")


def is_loopback(host: str) -> bool:
    """True for loopback peers — the trusted local admin plane."""
    return host == "::1" or host == "localhost" or host.startswith("127.")


def _supplied_token(scope: dict) -> str:
    """Candidate token from headers or query string. Empty when none sent."""
    values: dict[str, str] = {}
    for key, value in scope.get("headers") or []:
        if isinstance(key, (bytes, bytearray)) and isinstance(value, (bytes, bytearray)):
            values[bytes(key).lower().decode("latin-1")] = bytes(value).decode("latin-1").strip()

    # 1. Authorization: Bearer <token> — the OpenAI-standard form.
    auth = values.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    if auth:
        return auth.strip()

    # 2. Custom header.
    if values.get("x-atlas-token"):
        return values["x-atlas-token"]

    # 3. Query fallback.
    qs = scope.get("query_string") or b""
    if isinstance(qs, (bytes, bytearray)):
        qs = bytes(qs).decode("latin-1")
    parsed = parse_qs(qs)
    candidates = parsed.get("access_token") or [""]
    return candidates[0].strip()


class AuthGateMiddleware:
    """Reject non-loopback clients that do not carry ATLAS_API_TOKEN.

    No-op when the token is unset/empty — the operator then relies on the
    bind address alone (loopback by default).
    """

    def __init__(self, app: Any, token: str = "") -> None:
        self.app = app
        self.token = token or ""

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if not self.token or scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        client = (scope.get("client") or ("", 0))[0]
        if not client or is_loopback(client):
            # Loopback: the plugin, the dashboard and the atlas CLI live here.
            await self.app(scope, receive, send)
            return

        supplied = _supplied_token(scope)
        if supplied and hmac.compare_digest(supplied, self.token):
            await self.app(scope, receive, send)
            return

        log.warning(
            "Auth gate refused %s %s from %s (token %s)",
            scope.get("method", "?"),
            scope.get("path", "?"),
            client,
            "wrong" if supplied else "missing",
        )
        await self._reject(send)

    async def _reject(self, send: Any) -> None:
        body = json.dumps(
            {
                "error": {
                    "message": (
                        "Unauthorized: this proxy hands out pooled API keys; "
                        "non-loopback access requires the configured ATLAS_API_TOKEN."
                    ),
                    "type": "auth_error",
                }
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b'Bearer realm="atlas-proxy"'),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})