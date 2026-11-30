from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


# Every test module in this suite puts the repo root on sys.path, because the
# tests live in tests/ and the packages they import (proxy, dashboard, tools)
# live at the repo root. Without this line `from tools import atlas_ops` raises
# ModuleNotFoundError at COLLECTION time, which aborts the whole run — not one
# failing test, every test in the suite.
_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from tools import atlas_ops  # noqa: E402


def test_request_log_summary_aggregates_and_uses_nearest_rank_percentiles(tmp_path: Path):
    path = tmp_path / "requests.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"provider": "openrouter", "status": 200, "latency_ms": 10}),
                json.dumps({"provider": "nvidia", "status": 502, "latency_ms": 40}),
                "not-json",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert atlas_ops.summarize_request_log(path) == {
        "schema_version": 1,
        "valid_lines": 2,
        "malformed_lines": 1,
        "by_provider": {"nvidia": 1, "openrouter": 1},
        "by_status": {"200": 1, "502": 1},
        "latency_ms": {"count": 2, "avg": 25.0, "p50": 10.0, "p95": 40.0},
    }


def test_request_log_summary_counts_non_object_json_as_malformed(tmp_path: Path):
    path = tmp_path / "requests.jsonl"
    path.write_text('{"provider":"openrouter","status":200}\n[]\nnull\n', encoding="utf-8")

    summary = atlas_ops.summarize_request_log(path)

    assert summary["valid_lines"] == 1
    assert summary["malformed_lines"] == 2


def test_request_log_summary_never_returns_sensitive_entry_fields(tmp_path: Path):
    path = tmp_path / "requests.jsonl"
    path.write_text(
        json.dumps({
            "provider": "openrouter",
            "status": 200,
            "latency_ms": 5,
            "client_ip": "203.0.113.7",
            "request_id": "synthetic-id",
            "request_body": "synthetic prompt",
        })
        + "\n",
        encoding="utf-8",
    )

    summary = atlas_ops.summarize_request_log(path)
    serialized = json.dumps(summary)

    for forbidden in ("client_ip", "203.0.113.7", "request_id", "synthetic-id", "request_body", "synthetic prompt"):
        assert forbidden not in serialized


def test_health_snapshot_returns_only_aggregate_fields(monkeypatch):
    calls = []

    def fake_get_json(url, timeout):
        calls.append(url)
        if url.endswith("/health"):
            return 200, {
                "status": "ok",
                "keys": {"total": 3, "healthy": 2},
                "providers": {"openrouter": {}, "nvidia": {}},
                "listen": "127.0.0.1:8788",
                "rate_limit_remaining": 17,
            }
        return 200, {"status": "ok"}

    monkeypatch.setattr(atlas_ops, "_get_json", fake_get_json, raising=False)
    result = atlas_ops.health_snapshot(proxy_port=8788, dashboard_port=8080, timeout=1.0)

    assert result == {
        "schema_version": 1,
        "ok": True,
        "proxy": {
            "state": "healthy", "http_status": 200, "status": "ok",
            "keys_total": 3, "keys_healthy": 2, "provider_count": 2,
        },
        "dashboard": {"state": "healthy", "http_status": 200, "status": "ok"},
    }
    assert len(calls) == 2
    assert all(url.startswith("http://127.0.0.1:") for url in calls)
    assert "listen" not in json.dumps(result)
    assert "rate_limit_remaining" not in json.dumps(result)


def test_health_snapshot_marks_rate_limited_and_unreachable(monkeypatch):
    def fake_get_json(url, timeout):
        if url.endswith("/health"):
            return 429, {"status": "rate_limited"}
        raise OSError("synthetic connection failure")

    monkeypatch.setattr(atlas_ops, "_get_json", fake_get_json, raising=False)
    result = atlas_ops.health_snapshot(proxy_port=8788, dashboard_port=8080, timeout=0.1)

    assert result["ok"] is False
    assert result["proxy"]["state"] == "rate_limited"
    assert result["dashboard"]["state"] == "unreachable"
    assert "synthetic connection failure" not in json.dumps(result)


def test_health_snapshot_rejects_invalid_ports():
    with pytest.raises(ValueError, match="port"):
        atlas_ops.health_snapshot(proxy_port=0, dashboard_port=8080, timeout=1.0)


def test_health_cli_json_returns_zero_when_both_services_are_healthy(monkeypatch, capsys):
    monkeypatch.setattr(atlas_ops, "health_snapshot", lambda **kwargs: {
        "schema_version": 1,
        "ok": True,
        "proxy": {"state": "healthy", "http_status": 200, "status": "ok",
                  "keys_total": 1, "keys_healthy": 1, "provider_count": 1},
        "dashboard": {"state": "healthy", "http_status": 200, "status": "ok"},
    })
    assert atlas_ops.main(["health", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_request_log_cli_strict_returns_two_when_log_is_malformed(tmp_path, capsys):
    path = tmp_path / "requests.jsonl"
    path.write_text("not-json\n", encoding="utf-8")
    assert atlas_ops.main(["request-log", "--file", str(path), "--json", "--strict"]) == 2
    output = capsys.readouterr().out
    assert json.loads(output)["malformed_lines"] == 1
    assert str(path) not in output