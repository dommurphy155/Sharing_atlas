"""Tests for the dashboard's ``/health/keys`` shape handling.

Both bugs covered here shipped silently and stayed invisible in the UI:

- ``key_service._live_by_index()`` read a top-level ``"keys"`` array that
  ``GET /health/keys`` does not have (it nests per-key rows under
  ``providers.<name>.keys``), so every Keypool row showed UNKNOWN / 0
  requests / no latency forever.
- ``proxy_client.live_summary()`` read a top-level ``"summary"`` that does
  not exist either, falling through to ``/health``'s keys dict (total/healthy
  only), so cooling / suspended / in_flight read 0 on the Overview and Live
  strips even with a full pool.

The proxy response shape is pinned below as a fixture (same shape as
``tests/test_overview_endpoint.py``) so the dashboard cannot silently drift
from the API again.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_ROOT = str(Path(__file__).resolve().parents[1] / "dashboard")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from api.services import key_service, proxy_client  # noqa: E402

# Exact live shape returned by the proxy: per-provider "summary" + "keys",
# never a top-level "summary"/"keys".
KEY_HEALTH_SHAPE = {
    "status": "ok",
    "providers": {
        "openrouter": {
            "summary": {"total": 4, "healthy": 3, "cooling": 1,
                        "suspended": 0, "in_flight": 2},
            "keys": [
                {"index": 0, "state": "HEALTHY", "in_flight": 1,
                 "consecutive_errors": 0, "total_requests": 10,
                 "total_errors": 1, "last_status": 200,
                 "last_latency_ms": 42.0, "cooldown_remaining_s": 0.0},
                {"index": 1, "state": "COOLING", "in_flight": 1,
                 "consecutive_errors": 2, "total_requests": 6,
                 "total_errors": 5, "last_status": 429,
                 "last_latency_ms": 0.0, "cooldown_remaining_s": 8.0},
                {"index": 2, "state": "HEALTHY", "in_flight": 0,
                 "consecutive_errors": 0, "total_requests": 0,
                 "total_errors": 0, "last_status": 0,
                 "last_latency_ms": 0.0, "cooldown_remaining_s": 0.0},
                {"index": 3, "state": "HEALTHY (recovered)", "in_flight": 0,
                 "consecutive_errors": 0, "total_requests": 3,
                 "total_errors": 0, "last_status": 200,
                 "last_latency_ms": 31.0, "cooldown_remaining_s": 0.0},
            ],
        },
        "nvidia": {
            "summary": {"total": 1, "healthy": 1, "cooling": 0,
                        "suspended": 0, "in_flight": 1},
            "keys": [
                {"index": 0, "state": "HEALTHY", "in_flight": 1,
                 "consecutive_errors": 0, "total_requests": 2,
                 "total_errors": 0, "last_status": 200,
                 "last_latency_ms": 90.0, "cooldown_remaining_s": 0.0},
            ],
        },
    },
}

# /health carries only total/healthy — the old fallback path.
HEALTH_SHAPE = {"status": "ok", "keys": {"total": 5, "healthy": 4},
                "listen": "0.0.0.0:8788"}

ROOT_SHAPE = {"service": "Atlas Proxy", "provider": "openrouter"}


def _fake_cfg() -> SimpleNamespace:
    return SimpleNamespace(PROVIDER="openrouter", get_key_prefix=lambda: "sk-")


# ---------------------------------------------------------------------------
# live_summary — the Overview / Live strips
# ---------------------------------------------------------------------------

def test_live_summary_aggregates_every_provider() -> None:
    with patch.object(proxy_client, "health", return_value=HEALTH_SHAPE), \
         patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE), \
         patch.object(proxy_client, "root_info", return_value=ROOT_SHAPE):
        out = proxy_client.live_summary()
    assert out["reachable"] is True
    # 4 openrouter + 1 nvidia, with the cooling/in-flight figures summed too
    assert out["keys"] == {"total": 5, "healthy": 4, "cooling": 1,
                           "suspended": 0, "in_flight": 3}


def test_live_summary_clean_when_proxy_unreachable() -> None:
    with patch.object(proxy_client, "health", return_value=None), \
         patch.object(proxy_client, "key_health", return_value=None), \
         patch.object(proxy_client, "root_info", return_value=None):
        out = proxy_client.live_summary()
    assert out["reachable"] is False
    assert out["keys"]["total"] == 0
    assert out["keys"]["in_flight"] == 0


# ---------------------------------------------------------------------------
# _live_by_index — the Keypool page's live columns
# ---------------------------------------------------------------------------

# Comments and foreign-prefix lines are not in the pool; the pool index is the
# position in the *enabled* sequence (line 0, line 1), not the line number.
KEY_FILE_LINES = [
    "sk-or-v1-aaa",            # line 0 — pool position 0
    "sk-or-v1-bbb",            # line 1 — pool position 1
    "# sk-or-v1-ccc",          # line 2 — disabled, not loaded
    "hf_otherproviderkey",     # line 3 — different provider's key file entry
]


def test_live_by_index_joins_on_enabled_sequence() -> None:
    with patch.object(key_service, "_read_lines", return_value=KEY_FILE_LINES), \
         patch.object(key_service, "_proxy_config", _fake_cfg), \
         patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE):
        live = key_service._live_by_index()
    # The two enabled openrouter lines map to pool positions 0 and 1 — and the
    # COOLING row must reach the page, not UNKNOWN.
    assert set(live) == {0, 1}
    assert live[0]["state"] == "HEALTHY"
    assert live[0]["total_requests"] == 10
    assert live[1]["state"] == "COOLING"
    assert live[1]["last_status"] == 429


def test_list_keys_shows_live_state_on_the_row() -> None:
    """End-to-end: the Keypool table row carries the live pool state."""
    with patch.object(key_service, "_read_lines", return_value=KEY_FILE_LINES), \
         patch.object(key_service, "_proxy_config", _fake_cfg), \
         patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE):
        rows = key_service.list_keys()
    by_index = {r["index"]: r for r in rows}
    assert by_index[0]["state"] == "HEALTHY"
    assert by_index[0]["total_requests"] == 10
    assert by_index[0]["last_latency_ms"] == 42.0
    assert by_index[1]["state"] == "COOLING"
    assert by_index[1]["in_flight"] == 1
    # the disabled line stays DISABLED and never picks up pool stats
    assert by_index[2]["enabled"] is False
    assert by_index[2]["state"] == "DISABLED"


def test_live_by_index_empty_when_proxy_down() -> None:
    with patch.object(key_service, "_read_lines", return_value=KEY_FILE_LINES), \
         patch.object(key_service, "_proxy_config", _fake_cfg), \
         patch.object(proxy_client, "key_health", return_value=None):
        assert key_service._live_by_index() == {}


def test_live_by_index_ignores_inactive_provider_pools() -> None:
    """nvidia's pool index 0 must not overwrite the active provider's index 0."""
    with patch.object(key_service, "_read_lines", return_value=KEY_FILE_LINES), \
         patch.object(key_service, "_proxy_config", _fake_cfg), \
         patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE):
        live = key_service._live_by_index()
    # nvidia's row has last_latency_ms 90.0; openrouter's position-0 row 42.0
    assert live[0]["last_latency_ms"] == 42.0


# ---------------------------------------------------------------------------
# provider-scoped helpers used by analytics and the Keypool page
# ---------------------------------------------------------------------------

def test_provider_key_details_returns_only_that_provider() -> None:
    with patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE):
        rows = proxy_client.provider_key_details("nvidia")
    assert [r["index"] for r in rows] == [0]
    assert rows[0]["last_latency_ms"] == 90.0


def test_all_key_details_flattens_every_provider() -> None:
    with patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE):
        rows = proxy_client.all_key_details()
    # 4 openrouter + 1 nvidia
    assert len(rows) == 5


def test_aggregate_key_summary_sums_fields() -> None:
    with patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE):
        agg = proxy_client.aggregate_key_summary()
    assert agg == {"total": 5, "healthy": 4, "cooling": 1,
                   "suspended": 0, "in_flight": 3}


# ---------------------------------------------------------------------------
# analytics key_utilisation — the Analytics page's per-key table
# ---------------------------------------------------------------------------

def test_key_utilisation_joins_pool_index_to_live_state() -> None:
    """The proxy log's key_index is a pool index, and the pool index is the
    position in the enabled-key sequence — a masked/file-line join showed the
    wrong key whenever comments or a startup shuffle shifted the file."""
    from api.services import analytics_service, log_service

    log_rows = [
        {"key_index": 0, "state": "done"},
        {"key_index": 0, "state": "done"},
        {"key_index": 1, "state": "failed"},
        {"key_index": None, "state": "done"},
    ]
    with patch.object(proxy_client, "key_health", return_value=KEY_HEALTH_SHAPE), \
         patch.object(log_service.TAIL, "requests", return_value=log_rows):
        rows = analytics_service.key_utilisation(limit=10)
    by_idx = {r["index"]: r for r in rows}
    assert by_idx[0]["requests"] == 2
    assert by_idx[1]["requests"] == 1
    assert by_idx[1]["errors"] == 5          # live row, not a phantom 0
    assert by_idx[1]["state"] == "COOLING"
    assert by_idx[0]["masked"].startswith("sk-")  # pool-position mask, not "#0"