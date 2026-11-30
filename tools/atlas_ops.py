"""Read-only operator diagnostics for Atlas proxy and dashboard.

This module provides offline request-log aggregation and a local health snapshot.
No service modification or live provider calls are performed.
"""

from __future__ import annotations

import json
import math
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def summarize_request_log(path: str | Path) -> dict[str, Any]:
    """Aggregate a newline-delimited JSON request log into a compact summary.

    Args:
        path: Path to the JSONL log file.

    Returns:
        A dict with schema_version, valid_lines, malformed_lines,
        by_provider, by_status, and latency_ms (count, avg, p50, p95).

    Raises:
        OSError: If the file cannot be opened or read.
    """
    path = Path(path)
    valid_lines = 0
    malformed_lines = 0
    by_provider: dict[str, int] = {}
    by_status: dict[str, int] = {}
    latencies: list[float] = []

    allowed_providers = {"openrouter", "huggingface", "nvidia"}

    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                malformed_lines += 1
                continue

            if not isinstance(entry, dict):
                malformed_lines += 1
                continue

            valid_lines += 1

            # Provider aggregation
            provider = entry.get("provider")
            if provider in allowed_providers:
                by_provider[provider] = by_provider.get(provider, 0) + 1
            else:
                by_provider["other"] = by_provider.get("other", 0) + 1

            # Status aggregation
            status = entry.get("status")
            if isinstance(status, int) and 100 <= status <= 599:
                status_key = str(status)
            else:
                status_key = "unknown"
            by_status[status_key] = by_status.get(status_key, 0) + 1

            # Latency aggregation
            latency = entry.get("latency_ms")
            if isinstance(latency, (int, float)) and not isinstance(latency, bool):
                if math.isfinite(latency) and latency >= 0:
                    latencies.append(float(latency))

    # Compute latency statistics
    if latencies:
        latencies.sort()
        count = len(latencies)
        avg = sum(latencies) / count
        # Nearest-rank percentile: sorted_values[ceil(p * n) - 1]
        p50_idx = math.ceil(0.50 * count) - 1
        p95_idx = math.ceil(0.95 * count) - 1
        p50 = latencies[max(0, min(p50_idx, count - 1))]
        p95 = latencies[max(0, min(p95_idx, count - 1))]
        latency_stats = {
            "count": count,
            "avg": round(avg, 2),
            "p50": round(p50, 2),
            "p95": round(p95, 2),
        }
    else:
        latency_stats = {"count": 0, "avg": 0, "p50": 0, "p95": 0}

    # Ensure by_provider has all allowed providers (even if zero)
    for p in allowed_providers:
        by_provider.setdefault(p, 0)

    # Filter out zero-count providers to match test expectation
    by_provider = {k: v for k, v in by_provider.items() if v > 0}

    return {
        "schema_version": 1,
        "valid_lines": valid_lines,
        "malformed_lines": malformed_lines,
        "by_provider": by_provider,
        "by_status": by_status,
        "latency_ms": latency_stats,
    }


def _get_json(url: str, timeout: float) -> tuple[int | None, dict[str, Any] | None]:
    """Fetch JSON from a URL, returning (http_status, parsed_object_or_none)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "atlas-ops/0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            body = resp.read().decode("utf-8")
            try:
                data = json.loads(body)
                if isinstance(data, dict):
                    return status, data
                return status, None
            except json.JSONDecodeError:
                return status, None
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read().decode("utf-8"))
            if isinstance(data, dict):
                return e.code, data
        except Exception:
            pass
        return e.code, None
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, None


def health_snapshot(
    proxy_port: int,
    dashboard_port: int,
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Take a read-only health snapshot of the local proxy and dashboard.

    Args:
        proxy_port: Port where the Atlas proxy is listening.
        dashboard_port: Port where the Atlas dashboard is listening.
        timeout: Request timeout in seconds.

    Returns:
        A dict with schema_version, ok, proxy state, and dashboard state.
    """
    if not isinstance(proxy_port, int) or not (1 <= proxy_port <= 65535):
        raise ValueError("proxy_port must be an integer in [1, 65535]")
    if not isinstance(dashboard_port, int) or not (1 <= dashboard_port <= 65535):
        raise ValueError("dashboard_port must be an integer in [1, 65535]")
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a positive finite number")

    proxy_url = f"http://127.0.0.1:{proxy_port}/health"
    dashboard_url = f"http://127.0.0.1:{dashboard_port}/api/health"

    proxy_status, proxy_data = _get_json(proxy_url, timeout)
    dashboard_status, dashboard_data = _get_json(dashboard_url, timeout)

    # Classify proxy state
    if proxy_status == 200 and isinstance(proxy_data, dict):
        proxy_state_raw = proxy_data.get("status")
        if proxy_state_raw == "ok":
            proxy_state = "healthy"
        elif proxy_state_raw == "degraded":
            proxy_state = "degraded"
        else:
            proxy_state = "invalid_response"
    elif proxy_status == 429:
        proxy_state = "rate_limited"
    elif proxy_status is not None:
        proxy_state = "unreachable"
    else:
        proxy_state = "unreachable"

    # Classify dashboard state
    if dashboard_status == 200 and isinstance(dashboard_data, dict):
        dashboard_state_raw = dashboard_data.get("status")
        if dashboard_state_raw == "ok":
            dashboard_state = "healthy"
        else:
            dashboard_state = "invalid_response"
    elif dashboard_status is not None:
        dashboard_state = "unreachable"
    else:
        dashboard_state = "unreachable"

    # Extract aggregate counts from proxy response
    keys_total = 0
    keys_healthy = 0
    provider_count = 0
    if isinstance(proxy_data, dict):
        keys_info = proxy_data.get("keys", {})
        if isinstance(keys_info, dict):
            keys_total = int(keys_info.get("total", 0) or 0)
            keys_healthy = int(keys_info.get("healthy", 0) or 0)
        providers = proxy_data.get("providers", {})
        if isinstance(providers, dict):
            provider_count = len(providers)

    ok = proxy_state == "healthy" and dashboard_state == "healthy"

    return {
        "schema_version": 1,
        "ok": ok,
        "proxy": {
            "state": proxy_state,
            "http_status": proxy_status if proxy_status is not None else 0,
            "status": proxy_data.get("status") if isinstance(proxy_data, dict) else None,
            "keys_total": keys_total,
            "keys_healthy": keys_healthy,
            "provider_count": provider_count,
        },
        "dashboard": {
            "state": dashboard_state,
            "http_status": dashboard_status if dashboard_status is not None else 0,
            "status": dashboard_data.get("status") if isinstance(dashboard_data, dict) else None,
        },
    }


def main(argv: list[str]) -> int:
    """CLI entry point for atlas_ops.

    Usage:
        python -m tools.atlas_ops health [--proxy-port 8788] [--dashboard-port 8080] [--timeout 1.5] [--json]
        python -m tools.atlas_ops request-log [--file PATH] [--json] [--strict]
    """
    import argparse

    parser = argparse.ArgumentParser(prog="atlas-ops", description="Atlas operator diagnostics")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # health subcommand
    health_parser = subparsers.add_parser("health", help="Local health snapshot")
    health_parser.add_argument("--proxy-port", type=int, default=8788, help="Proxy port (default: 8788)")
    health_parser.add_argument("--dashboard-port", type=int, default=8080, help="Dashboard port (default: 8080)")
    health_parser.add_argument("--timeout", type=float, default=1.5, help="Request timeout in seconds (default: 1.5)")
    health_parser.add_argument("--json", action="store_true", help="Output JSON")

    # request-log subcommand
    log_parser = subparsers.add_parser("request-log", help="Aggregate request log")
    log_parser.add_argument("--file", type=str, help="Path to JSONL log file (falls back to REQUEST_LOG env var)")
    log_parser.add_argument("--json", action="store_true", help="Output JSON")
    log_parser.add_argument("--strict", action="store_true", help="Exit 2 if malformed lines exist")

    args = parser.parse_args(argv)

    if args.command == "health":
        try:
            result = health_snapshot(
                proxy_port=args.proxy_port,
                dashboard_port=args.dashboard_port,
                timeout=args.timeout,
            )
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2

        if args.json:
            print(json.dumps(result, separators=(",", ":")))
        else:
            # Human-readable output
            print(f"proxy:   {result['proxy']['state']} (HTTP {result['proxy']['http_status']})")
            print(f"dashboard: {result['dashboard']['state']} (HTTP {result['dashboard']['http_status']})")
            print(f"keys:     {result['proxy']['keys_healthy']}/{result['proxy']['keys_total']} healthy")
            print(f"providers: {result['proxy']['provider_count']}")

        return 0 if result["ok"] else 1

    elif args.command == "request-log":
        log_path = args.file or os.environ.get("REQUEST_LOG")
        if not log_path:
            print("error: --file PATH or REQUEST_LOG env var required", file=sys.stderr)
            return 2

        try:
            result = summarize_request_log(log_path)
        except OSError as e:
            print(f"error: cannot read log file: {e}", file=sys.stderr)
            return 2

        if args.json:
            print(json.dumps(result, separators=(",", ":")))
        else:
            print(f"valid lines:   {result['valid_lines']}")
            print(f"malformed:     {result['malformed_lines']}")
            print(f"by provider:   {result['by_provider']}")
            print(f"by status:     {result['by_status']}")
            print(f"latency (ms):  {result['latency_ms']}")

        if args.strict and result["malformed_lines"] > 0:
            return 2
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))