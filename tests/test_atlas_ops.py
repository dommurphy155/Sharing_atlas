from __future__ import annotations

import json
from pathlib import Path

import pytest


# Import will fail initially - that's expected for RED phase
from tools import atlas_ops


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