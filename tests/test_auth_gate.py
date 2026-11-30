"""Tests for AuthGateMiddleware.

Run with: python -m pytest tests/test_auth_gate.py -v

Deliberately synchronous, like the rest of the suite: pytest-asyncio is not
a project dependency, so an `async def` test would never be awaited and
would silently vanish. The async middleware is driven with asyncio.run().
"""

import asyncio
import os
import sys
from unittest.mock import AsyncMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proxy.auth_gate import AuthGateMiddleware, is_loopback  # noqa: E402

TOKEN = "test-token-123"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_scope(path="/health", method="GET", headers=None,
               client=("203.0.113.9", 55555), query_string=b"", type_="http"):
    """A minimal but valid ASGI HTTP scope (mirrors the request-logger tests)."""
    return {
        "type": type_,
        "asgi": {"version": "3.0", "spec_version": "2.1"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query_string,
        "root_path": "",
        "headers": headers or [],
        "client": client,
    }


def sent_status(send):
    for call in send.call_args_list:
        msg = call.args[0]
        if isinstance(msg, dict) and msg.get("type") == "http.response.start":
            return msg.get("status")
    return None


def run_gate(scope, token=TOKEN):
    """Drive the middleware once; return (app_called, status_or_None)."""
    app = AsyncMock()
    send = AsyncMock()
    mw = AuthGateMiddleware(app, token=token)
    asyncio.run(mw(scope, AsyncMock(), send))
    return app.called, sent_status(send)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_is_loopback():
    assert is_loopback("127.0.0.1")
    assert is_loopback("127.63.9.1")
    assert is_loopback("::1")
    assert is_loopback("localhost")
    assert not is_loopback("192.168.1.164")
    assert not is_loopback("203.0.113.9")
    assert not is_loopback("")


def test_no_token_configured_passes_everything():
    """Without ATLAS_API_TOKEN the gate is a no-op — bind address rules."""
    called, status = run_gate(make_scope(), token="")
    assert called and status is None


def test_loopback_client_never_needs_token():
    called, status = run_gate(make_scope(client=("127.0.0.1", 55555)))
    assert called and status is None


def test_lan_client_without_token_refused():
    called, status = run_gate(make_scope())
    assert not called and status == 401


def test_lan_client_wrong_token_refused():
    headers = [(b"authorization", b"Bearer nope")]
    called, status = run_gate(make_scope(headers=headers))
    assert not called and status == 401


def test_lan_client_with_bearer_token_passes():
    headers = [(b"authorization", f"Bearer {TOKEN}".encode())]
    called, status = run_gate(make_scope(headers=headers))
    assert called and status is None


def test_lan_client_with_custom_header_passes():
    headers = [(b"x-atlas-token", TOKEN.encode())]
    called, status = run_gate(make_scope(headers=headers))
    assert called and status is None


def test_lan_client_with_query_token_passes():
    scope = make_scope(query_string=f"access_token={TOKEN}".encode())
    called, status = run_gate(scope)
    assert called and status is None


def test_non_http_scope_passes_untouched():
    """Lifespan/websocket scopes have no client — never blocked."""
    called, status = run_gate(make_scope(type_="lifespan"))
    assert called and status is None


def test_missing_client_field_passes():
    """A scope without a client (unit tests, odd servers) is not refused."""
    scope = make_scope()
    scope["client"] = None
    called, status = run_gate(scope)
    assert called and status is None


def test_refusal_sends_json_body():
    app = AsyncMock()
    send = AsyncMock()
    mw = AuthGateMiddleware(app, token=TOKEN)
    asyncio.run(mw(make_scope(), AsyncMock(), send))
    kinds = [c.args[0].get("type") for c in send.call_args_list]
    assert kinds == ["http.response.start", "http.response.body"]
    start = send.call_args_list[0].args[0]
    header_names = [bytes(k).lower() for k, _ in start["headers"]]
    assert b"www-authenticate" in header_names
    assert b"content-length" in header_names