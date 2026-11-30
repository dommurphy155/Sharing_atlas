"""Tests for the request inspector API contract (Feature #10).

The dashboard Inspector page was built against assumed response shapes. These
tests pin the contract that actually ships: the proxy's /admin/requests
passthrough, the 404 mapping for an unknown id, and the reauth gate on the
destructive clear.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

_ROOT = str(Path(__file__).resolve().parents[1] / "dashboard")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from fastapi import HTTPException  # noqa: E402
from api.routers import inspector as ir  # noqa: E402
from api.services import inspector_client  # noqa: E402

# The exact shapes the live proxy returned on 2026-11-29, captured from
# curl and kept here so the page cannot silently drift from the API.
LIST_SHAPE = {
    "total": 1,
    "limit": 50,
    "offset": 0,
    "items": [{
        "request_id": "faf509740dae41e0",
        "ts": 1795930787.99,
        "provider": "nvidia",
        "endpoint": "completions",
        "model": "openrouter/qwen-qwen2-5-32b-instruct",
        "harness": "claude_code",
        "namespace": None,
        "affinity_id": "session-final",
        "key_index": 0,
        "status": 404,
        "latency_ms": 90.2,
        "prompt_tokens": None,
        "completion_tokens": None,
        "error": None,
        "replayed_from": None,
        "has_request_body": True,
        "has_response_body": False,
    }],
}

STATS_SHAPE = {
    "status": "ok",
    "ring_size": 0,
    "ring_capacity": 1000,
    "keep_responses": False,
    "db": "/home/x/Projects/Sharing_atlas/data/proxy_data/requests.db",
    "db_available": True,
    "total": 1,
    "by_provider": {"nvidia": 1},
    "by_status": {"404": 1},
}

DETAIL_SHAPE = {
    "request_id": "faf509740dae41e0",
    "provider": "nvidia",
    "status": 404,
    "request_body": '{"model":"m","messages":[]}',
    "response_body": None,
}


def _fake_request():
    return object()  # the handlers forward it to the mocked deps only


class TestListContract:
    """The page reads r.items and r.total; they must survive the passthrough."""

    def test_items_and_total_pass_through_unchanged(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "requests", return_value=LIST_SHAPE):
            out = ir.list_requests(_fake_request())
        assert out is LIST_SHAPE
        assert out["items"][0]["request_id"] == "faf509740dae41e0"
        # Fields the table columns bind to.
        row = out["items"][0]
        for key in ("provider", "model", "harness", "namespace", "key_index",
                    "status", "latency_ms", "prompt_tokens", "completion_tokens"):
            assert key in row

    def test_filters_reach_the_client(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "requests", return_value=LIST_SHAPE) as m:
            ir.list_requests(_fake_request(), provider="nvidia", status=404,
                             harness="claude_code", limit=10, offset=5)
        assert m.call_args.kwargs == {
            "provider": "nvidia", "status": 404, "harness": "claude_code",
            "namespace": None, "model": None, "endpoint": None,
            "limit": 10, "offset": 5,
        }

    def test_proxy_down_raises_503_not_a_crash(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "requests", return_value=None):
            try:
                ir.list_requests(_fake_request())
            except HTTPException as e:
                assert e.status_code == 503
            else:
                raise AssertionError("expected HTTPException(503)")


class TestStatsContract:
    """The stat strip reads total / ring_size / ring_capacity / db_available /
    keep_responses."""

    def test_all_strip_fields_present(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "stats", return_value=STATS_SHAPE):
            out = ir.inspector_stats(_fake_request())
        for key in ("total", "ring_size", "ring_capacity", "db_available",
                    "keep_responses"):
            assert key in out, key

    def test_proxy_down_raises_503(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "stats", return_value=None):
            try:
                ir.inspector_stats(_fake_request())
            except HTTPException as e:
                assert e.status_code == 503
            else:
                raise AssertionError("expected HTTPException(503)")


class TestDetailContract:
    """The modal reads selected.request_body / response_body."""

    def test_bodies_present(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "detail", return_value=DETAIL_SHAPE):
            out = ir.request_detail(_fake_request(), "faf509740dae41e0")
        assert out["request_body"] == '{"model":"m","messages":[]}'
        # None is a real value: the page shows "not retained", not a crash.
        assert out["response_body"] is None

    def test_unknown_id_becomes_404(self):
        payload = {"error": "not found"}
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "detail", return_value=payload):
            try:
                ir.request_detail(_fake_request(), "nope")
            except HTTPException as e:
                assert e.status_code == 404
                assert "No such recorded request" in str(e.detail)
            else:
                raise AssertionError("expected HTTPException(404)")

    def test_proxy_down_raises_503(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "detail", return_value=None):
            try:
                ir.request_detail(_fake_request(), "x")
            except HTTPException as e:
                assert e.status_code == 503
            else:
                raise AssertionError("expected HTTPException(503)")


class TestClearIsGated:
    """Clearing the history must need the session AND a password reauth."""

    def test_wrong_password_is_refused(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(ir, "require_reauth", return_value=False), \
             patch.object(inspector_client, "clear") as clear_mock:
            try:
                ir.clear_requests(_fake_request(), {"password": "wrong"})
            except HTTPException as e:
                assert e.status_code == 403
            else:
                raise AssertionError("expected HTTPException(403)")
        clear_mock.assert_not_called()

    def test_correct_password_forwards_the_clear(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(ir, "require_reauth", return_value=True), \
             patch.object(inspector_client, "clear",
                          return_value={"cleared": 12}) as clear_mock:
            out = ir.clear_requests(_fake_request(), {"password": "right"})
        assert out == {"cleared": 12}
        clear_mock.assert_called_once()

    def test_empty_payload_is_refused_not_crashed(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(ir, "require_reauth", return_value=False), \
             patch.object(inspector_client, "clear") as clear_mock:
            try:
                ir.clear_requests(_fake_request(), {})
            except HTTPException as e:
                assert e.status_code == 403
            else:
                raise AssertionError("expected HTTPException(403)")
        clear_mock.assert_not_called()


class TestRequestLogContract:
    """The Inspector "Analytics log" tab reads r.status / r.stats /
    r.entries / r.total; they must survive the passthrough."""

    LOG_SHAPE = {
        "status": "ok",
        "log_path": "/root/atlas/data/proxy_data/requests.jsonl",
        "total": 2,
        "limit": 100,
        "offset": 0,
        "stats": {
            "total_requests": 2, "by_provider": {"openrouter": 2},
            "by_model": {"m": 2}, "status_counts": {"200": 2},
            "avg_latency_ms": 4.0, "p95_latency_ms": 6.0,
        },
        "entries": [
            {"timestamp": 1795935000, "provider": "openrouter", "status": 200,
             "latency_ms": 6.0, "bytes": 252, "endpoint": "/v1/messages",
             "method": "POST", "client_ip": "127.0.0.1",
             "model": "openrouter/stub-model"},
            {"timestamp": 1795934900, "provider": "openrouter", "status": 200,
             "latency_ms": 2.0, "bytes": 100, "endpoint": "/health",
             "method": "GET", "client_ip": "127.0.0.1"},
        ],
    }

    def test_entries_and_stats_pass_through_unchanged(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "request_log", return_value=self.LOG_SHAPE):
            out = ir.request_log(_fake_request())
        assert out is self.LOG_SHAPE
        row = out["entries"][0]
        for key in ("provider", "model", "status", "latency_ms", "bytes",
                    "endpoint", "method", "client_ip", "timestamp"):
            assert key in row, key
        assert "total_requests" in out["stats"]

    def test_filters_reach_the_client(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "request_log",
                          return_value=self.LOG_SHAPE) as m:
            ir.request_log(_fake_request(), provider="openrouter", status=200,
                           limit=25, offset=25)
        assert m.call_args.kwargs == {
            "provider": "openrouter", "status": 200, "limit": 25, "offset": 25,
        }

    def test_disabled_payload_is_passed_through_not_hidden(self):
        disabled = dict(self.LOG_SHAPE, status="disabled", entries=[], total=0)
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "request_log", return_value=disabled):
            out = ir.request_log(_fake_request())
        # The UI must see "disabled" so it can tell the user to set REQUEST_LOG.
        assert out["status"] == "disabled"
        assert out["entries"] == []

    def test_proxy_down_raises_503(self):
        with patch.object(ir, "require_session"), \
             patch.object(ir, "rate_limit"), \
             patch.object(inspector_client, "request_log", return_value=None):
            try:
                ir.request_log(_fake_request())
            except HTTPException as e:
                assert e.status_code == 503
            else:
                raise AssertionError("expected HTTPException(503)")


class TestRoutesAreMountedUnderApi:
    """api.ts prepends /api; the router prefix must agree."""

    def test_router_prefix_is_api(self):
        assert ir.router.prefix == "/api"

    def test_all_paths_exist(self):
        paths = {r.path for r in ir.router.routes}
        assert "/api/inspector/requests" in paths
        assert "/api/inspector/stats" in paths
        assert "/api/inspector/requests/{request_id}" in paths
        assert "/api/inspector/request-log" in paths