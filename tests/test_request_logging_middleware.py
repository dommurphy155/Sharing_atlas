"""Tests for RequestLoggingMiddleware.

Run with: python -m pytest tests/test_request_logging_middleware.py -v

Deliberately synchronous, like the rest of the suite: pytest-asyncio is not
a project dependency, so an `async def` test would never be awaited and
would silently vanish. The async middleware is driven with asyncio.run().
"""

import pytest
import json
import os
import sys
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import proxy.request_logger as rl
from proxy.request_logger import RequestLoggingMiddleware, RequestInspector


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_scope(path="/health", method="GET", headers=None, client=("127.0.0.1", 55555)):
    """A minimal but valid ASGI HTTP scope."""
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.1"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "client": client,
    }


def ok_app(state=None, status=200, body=b'{"status":"ok"}'):
    """An inner ASGI app that responds successfully.

    `state` simulates what handlers publish on request.state.
    """
    async def app(scope, receive, send):
        if state:
            scope["state"].update(state)
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        })
        await send({"type": "http.response.body", "body": body})
    return app


def boom_app(scope, receive, send):
    """An inner ASGI app that raises before any response."""
    raise RuntimeError("handler exploded")


def run(mw, scope):
    """Drive the middleware once; return the messages it sent downstream."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(mw(scope, receive, send))
    return sent


@pytest.fixture
def log_env(tmp_path, monkeypatch):
    """Isolate the REQUEST_LOG env var and the global logger between tests."""
    monkeypatch.delenv("REQUEST_LOG", raising=False)
    saved = rl._global_logger
    rl._global_logger = None
    yield tmp_path / "requests.jsonl"
    rl._global_logger = saved


def enable_logging(log_env, monkeypatch):
    """Point the global logger at the test file; returns the log path."""
    monkeypatch.setenv("REQUEST_LOG", str(log_env))
    return log_env


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestRequestLoggingMiddleware:
    """Test suite for the ASGI request-logging middleware."""

    def test_logs_successful_request(self, log_env, monkeypatch):
        """A normal request/response produces one complete log entry."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(ok_app(state={
            "atlas_provider": "openrouter",
            "atlas_model": "claude-opus-5",
            "atlas_harness": "claude-code",
            "atlas_namespace": "tenant-a",
            "atlas_request_id": "req-123",
        }))

        sent = run(mw, make_scope(path="/v1/messages", method="POST"))

        # The response was passed through untouched
        assert sent[0]["type"] == "http.response.start"
        assert sent[0]["status"] == 200
        assert sent[1]["body"] == b'{"status":"ok"}'

        entries = RequestInspector(str(log_env)).read_entries()
        assert len(entries) == 1
        e = entries[0]
        assert e["provider"] == "openrouter"
        assert e["model"] == "claude-opus-5"
        assert e["harness"] == "claude-code"
        assert e["namespace"] == "tenant-a"
        assert e["request_id"] == "req-123"
        assert e["status"] == 200
        assert e["bytes"] == len(b'{"status":"ok"}')
        assert e["endpoint"] == "/v1/messages"
        assert e["method"] == "POST"
        assert e["client_ip"] == "127.0.0.1"
        assert e["latency_ms"] >= 0
        assert "timestamp" in e and "iso_time" in e

    def test_no_request_log_noop(self, log_env, monkeypatch):
        """Without REQUEST_LOG nothing is written and requests still work."""
        # REQUEST_LOG unset by the log_env fixture
        mw = RequestLoggingMiddleware(ok_app())
        sent = run(mw, make_scope())
        assert sent[0]["status"] == 200
        assert not log_env.exists()

    def test_logs_error_status(self, log_env, monkeypatch):
        """Non-2xx responses from early-return paths are logged as-is."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(ok_app(status=429, body=b'{"status":"rate_limited"}'))

        run(mw, make_scope(path="/health"))

        entries = RequestInspector(str(log_env)).read_entries()
        assert len(entries) == 1
        assert entries[0]["status"] == 429
        assert entries[0]["endpoint"] == "/health"
        assert entries[0]["bytes"] == len(b'{"status":"rate_limited"}')

    def test_logs_handler_exception_and_reraises(self, log_env, monkeypatch):
        """Handler crash: the exception propagates AND a record is written."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(boom_app)

        with pytest.raises(RuntimeError, match="handler exploded"):
            run(mw, make_scope(path="/v1/chat/completions"))

        entries = RequestInspector(str(log_env)).read_entries()
        assert len(entries) == 1
        assert entries[0]["status"] == 0  # no response ever started
        assert "handler exploded" in entries[0]["error"]

    def test_client_ip_prefers_forwarded_header(self, log_env, monkeypatch):
        """X-Forwarded-For wins over the socket peer."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(ok_app())

        run(mw, make_scope(headers=[(b"x-forwarded-for", b"203.0.113.7, 10.0.0.1")]))

        entries = RequestInspector(str(log_env)).read_entries()
        assert entries[0]["client_ip"] == "203.0.113.7"

    def test_client_ip_falls_back_to_x_real_ip(self, log_env, monkeypatch):
        """X-Real-IP is honoured when X-Forwarded-For is absent."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(ok_app())

        run(mw, make_scope(headers=[(b"x-real-ip", b"198.51.100.9")]))

        entries = RequestInspector(str(log_env)).read_entries()
        assert entries[0]["client_ip"] == "198.51.100.9"

    def test_client_ip_forwarded_with_port(self, log_env, monkeypatch):
        """A forwarded entry carrying :port is normalised to the bare IP."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(ok_app())

        run(mw, make_scope(headers=[(b"x-forwarded-for", b"203.0.113.8:4123")]))

        entries = RequestInspector(str(log_env)).read_entries()
        assert entries[0]["client_ip"] == "203.0.113.8"

    def test_client_ip_falls_back_to_scope_client(self, log_env, monkeypatch):
        """No proxy headers: the socket peer is used."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(ok_app())

        run(mw, make_scope(client=("10.1.2.3", 51000)))

        entries = RequestInspector(str(log_env)).read_entries()
        assert entries[0]["client_ip"] == "10.1.2.3"

    def test_missing_context_defaults_to_unknown(self, log_env, monkeypatch):
        """Endpoints that publish nothing (e.g. /stats) log provider unknown."""
        enable_logging(log_env, monkeypatch)
        mw = RequestLoggingMiddleware(ok_app())

        run(mw, make_scope(path="/stats"))

        entries = RequestInspector(str(log_env)).read_entries()
        assert len(entries) == 1
        assert entries[0]["provider"] == "unknown"
        assert "model" not in entries[0]  # no fabricated model entries

    def test_non_http_scope_passes_through(self, log_env, monkeypatch):
        """Lifespan/websocket scopes are forwarded unlogged."""
        enable_logging(log_env, monkeypatch)
        seen = []

        async def app(scope, receive, send):
            seen.append(scope["type"])

        mw = RequestLoggingMiddleware(app)
        # Drive a lifespan scope through the middleware directly.
        asyncio.run(mw({"type": "lifespan"}, None, None))
        assert seen == ["lifespan"]
        assert not log_env.exists()

    def test_sums_body_bytes_across_chunks(self, log_env, monkeypatch):
        """SSE-style multi-chunk bodies are summed, not just the last chunk."""
        enable_logging(log_env, monkeypatch)

        async def chunked_app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            for piece in (b"aaaa", b"bbbbbb", b"cc"):
                await send({"type": "http.response.body", "body": piece, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})

        mw = RequestLoggingMiddleware(chunked_app)
        run(mw, make_scope(path="/v1/chat/completions", method="POST"))

        entries = RequestInspector(str(log_env)).read_entries()
        assert len(entries) == 1
        assert entries[0]["bytes"] == 4 + 6 + 2

    def test_never_raises_even_if_logger_fails(self, log_env, monkeypatch):
        """A broken logger must not break requests."""
        enable_logging(log_env, monkeypatch)

        def boom(self=None):
            raise ValueError("logger is down")

        monkeypatch.setattr(rl, "get_request_logger", boom)
        mw = RequestLoggingMiddleware(ok_app())

        sent = run(mw, make_scope())  # must not raise
        assert sent[0]["status"] == 200


class TestAdminRequestLogEndpoint:
    """The /admin/request-log handler the dashboard reads (routes.py).

    Driven synchronously (asyncio.run) per the project's no-pytest-asyncio
    convention.
    """

    @staticmethod
    def _write_entries(path):
        logger = rl.RequestLogger(str(path))
        logger.log_request({"provider": "openrouter", "status": 200,
                            "model": "openrouter/stub-model", "latency_ms": 4,
                            "bytes": 252, "endpoint": "/v1/messages",
                            "method": "POST", "client_ip": "127.0.0.1"})
        logger.log_request({"provider": "nvidia", "status": 500,
                            "latency_ms": 9, "bytes": 10, "endpoint": "/stats",
                            "method": "GET", "client_ip": "10.0.0.9"})
        logger.close()

    def test_returns_entries_newest_first_with_stats(self, log_env, monkeypatch):
        import json as _json
        from fastapi.responses import JSONResponse
        from fastapi import Request

        monkeypatch.setenv("REQUEST_LOG", str(log_env))
        rl._global_logger = None
        self._write_entries(log_env)

        from proxy.routes import admin_request_log

        # Create a mock request object
        mock_request = MagicMock(spec=Request)
        mock_request.client = MagicMock()
        mock_request.client.host = "127.0.0.1"

        resp = asyncio.run(admin_request_log(request=mock_request))
        assert isinstance(resp, JSONResponse)
        data = _json.loads(bytes(resp.body))

        assert data["status"] == "ok"
        assert data["total"] == 2
        # Newest first: the nvidia 500 was written last.
        assert data["entries"][0]["provider"] == "nvidia"
        assert data["entries"][0]["status"] == 500
        assert data["stats"]["total_requests"] == 2
        assert data["stats"]["by_provider"]["openrouter"]["count"] == 1
        assert data["log_path"] == str(log_env)
        rl._global_logger = None

    def test_filters_narrow_entries_and_stats(self, log_env, monkeypatch):
        import json as _json
        from fastapi import Request

        monkeypatch.setenv("REQUEST_LOG", str(log_env))
        rl._global_logger = None
        self._write_entries(log_env)

        from proxy.routes import admin_request_log

        # Create a mock request object
        mock_request = MagicMock(spec=Request)
        mock_request.client = MagicMock()
        mock_request.client.host = "127.0.0.1"

        data = _json.loads(bytes(asyncio.run(admin_request_log(request=mock_request, provider="openrouter")).body))
        assert data["total"] == 1
        assert data["entries"][0]["provider"] == "openrouter"
        # Stats aggregate the filtered view, not the whole file.
        assert data["stats"]["total_requests"] == 1
        rl._global_logger = None

    def test_disabled_without_request_log(self, monkeypatch):
        import json as _json
        from fastapi import Request

        monkeypatch.delenv("REQUEST_LOG", raising=False)
        rl._global_logger = None

        from proxy.routes import admin_request_log

        # Create a mock request object
        mock_request = MagicMock(spec=Request)
        mock_request.client = MagicMock()
        mock_request.client.host = "127.0.0.1"

        data = _json.loads(bytes(asyncio.run(admin_request_log(request=mock_request)).body))
        assert data["status"] == "disabled"
        assert data["entries"] == []
        assert data["stats"]["total_requests"] == 0