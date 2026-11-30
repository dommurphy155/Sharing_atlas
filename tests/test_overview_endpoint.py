"""Tests for the /api/overview handler (the post-login landing route).

Both bugs these cover shipped silently: the None-crash only fired while the
proxy was unreachable (2052 tracebacks in the dashboard log), and the
wrong-shape read left the metrics strip reading 0/— forever even with a full
healthy pool, because ``GET /health/keys`` nests per-key rows under
``providers.<name>.keys`` — there is no top-level ``keys`` array.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

_ROOT = str(Path(__file__).resolve().parents[1] / "dashboard")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from api.routers import system as sys_router  # noqa: E402

# The exact live shape returned by the proxy on 2026-11-29 (pinned as a
# fixture so the page cannot silently drift from the API).
KEY_HEALTH_SHAPE = {
    "status": "ok",
    "providers": {
        "openrouter": {
            "summary": {"total": 4, "healthy": 4, "cooling": 0, "suspended": 0,
                        "in_flight": 0, "provider": "openrouter"},
            "keys": [
                {"index": 0, "state": "HEALTHY", "last_latency_ms": 42.0,
                 "total_requests": 10, "total_errors": 1},
                {"index": 1, "state": "HEALTHY", "last_latency_ms": 58.0,
                 "total_requests": 6, "total_errors": 0},
            ],
        },
        "nvidia": {
            "summary": {"total": 1, "healthy": 1},
            "keys": [
                {"index": 0, "state": "HEALTHY", "last_latency_ms": 90.0,
                 "total_requests": 2, "total_errors": 0},
            ],
        },
    },
}

LIVE_SUMMARY_SHAPE = {
    "reachable": True,
    "proxy": {"status": "ok", "listen": "0.0.0.0:8788"},
    "keys": {"total": 5, "healthy": 5, "cooling": 0, "suspended": 0,
             "in_flight": 2},
}


def _patch_all(key_health=KEY_HEALTH_SHAPE, live=LIVE_SUMMARY_SHAPE):
    """Patch every dependency overview() touches; callers add more on top."""
    return [
        patch("api.routers.system.require_session"),
        patch("api.routers.system.log_service.poll"),
        patch("api.routers.system.proxy_client.key_health", return_value=key_health),
        patch("api.routers.system.proxy_client.live_summary", return_value=live),
        patch("api.routers.system.config_service.resolved", return_value={}),
        patch("api.routers.system.config_service.read_runtime_provider",
              return_value={"provider": "openrouter", "model": "m"}),
        patch("api.routers.system.runtime_service.status", return_value={}),
        patch("api.routers.system.log_service.TAIL.summary",
              return_value={"total": 11, "failed": 1}),
        patch("api.routers.system.analytics_service.series", return_value=[]),
        patch("api.routers.system.analytics_service.model_usage", return_value=[]),
        patch("api.routers.system.log_service.TAIL.recent_errors", return_value=[]),
        patch("api.routers.system.security.recent_audit", return_value=[]),
    ]


def _fake_request():
    return object()  # the handler forwards it to the mocked deps only


def _run_overview(**overrides):
    patches = _patch_all(**overrides)
    for p in patches:
        p.start()
    try:
        return sys_router.overview(_fake_request())
    finally:
        for p in patches:
            p.stop()


class TestOverviewMetrics:
    """The metrics strip must reflect the real per-key data."""

    def test_metrics_come_from_nested_key_rows(self):
        """Regression: top-level .get('keys') is always [] -> 0 requests, no
        latency, 0% error rate on a healthy pool."""
        out = _run_overview()
        m = out["metrics"]
        # 3 keys across providers with latency -> average of 42, 58, 90
        assert m["avg_latency_ms"] == 63.3
        assert m["total_requests"] == 18
        assert m["error_rate_pct"] == 5.56
        assert out["has_latency_history"] is True

    def test_active_requests_from_live_summary(self):
        out = _run_overview()
        assert out["metrics"]["active_requests"] == 2
        assert out["metrics"]["session_requests"] == 11


class TestOverviewSurvivesProxyDown:
    """proxy_client returns None when the proxy is unreachable — the landing
    route must degrade, never 500."""

    def test_key_health_none_does_not_crash(self):
        """The exact crash from the log: None.get() -> AttributeError -> 500."""
        out = _run_overview(key_health=None)
        m = out["metrics"]
        assert m["total_requests"] == 0
        assert m["avg_latency_ms"] is None
        assert m["error_rate_pct"] == 0.0
        assert out["has_latency_history"] is False

    def test_live_summary_none_does_not_crash(self):
        out = _run_overview(live=None)
        assert out["metrics"]["active_requests"] == 0
        assert out["live"] == {}

    def test_both_none_does_not_crash(self):
        out = _run_overview(key_health=None, live=None)
        assert out["metrics"]["total_requests"] == 0
        assert out["metrics"]["active_requests"] == 0

    def test_empty_providers_dict_does_not_crash(self):
        out = _run_overview(key_health={"status": "ok", "providers": {}})
        assert out["metrics"]["total_requests"] == 0