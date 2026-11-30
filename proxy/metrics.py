"""Prometheus metrics for the Atlas proxy."""

from __future__ import annotations

import time
from typing import Any, Dict

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

# Central registry — exposed via the /metrics endpoint in routes.py.
registry = CollectorRegistry()

# ---------------------------------------------------------------------------
# Request-level metrics
# ---------------------------------------------------------------------------
REQUEST_DURATION = Histogram(
    "atlas_proxy_request_duration_seconds",
    "Time from request receipt to response completion.",
    ["provider", "endpoint", "stream", "status"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0),
    registry=registry,
)

REQUEST_TOTAL = Counter(
    "atlas_proxy_requests_total",
    "Total requests handled, labelled by outcome.",
    ["provider", "endpoint", "stream", "status"],
    registry=registry,
)

# ---------------------------------------------------------------------------
# Key pool metrics
# ---------------------------------------------------------------------------
KEY_STATE = Gauge(
    "atlas_key_state",
    "Number of keys in each state (1 per key index, keyed by state).",
    ["provider", "key_index", "state"],
    registry=registry,
)

KEY_IN_FLIGHT = Gauge(
    "atlas_key_in_flight",
    "In-flight requests per key.",
    ["provider", "key_index"],
    registry=registry,
)

KEY_COOLDOWN_REMAINING = Gauge(
    "atlas_key_cooldown_remaining_seconds",
    "Seconds remaining in key cooldown/suspension.",
    ["provider", "key_index"],
    registry=registry,
)

# ---------------------------------------------------------------------------
# Circuit breaker metrics
# ---------------------------------------------------------------------------
CIRCUIT_STATE = Gauge(
    "atlas_circuit_state",
    "Circuit breaker state: 0=CLOSED, 1=OPEN, 2=HALF_OPEN.",
    ["provider"],
    registry=registry,
)

CIRCUIT_TRIPS = Counter(
    "atlas_circuit_trips_total",
    "Number of times the circuit breaker opened.",
    ["provider"],
    registry=registry,
)

# ---------------------------------------------------------------------------
# Cache metrics (populated when the cache feature is present)
# ---------------------------------------------------------------------------
CACHE_OPS = Counter(
    "atlas_cache_ops_total",
    "Cache operation outcomes.",
    ["op", "result"],  # op: hit|miss|store|evict; result: ok|error
    registry=registry,
)

# ---------------------------------------------------------------------------
# Streaming metrics
# ---------------------------------------------------------------------------
STREAM_FRAMES = Counter(
    "atlas_stream_frames_total",
    "Upstream SSE frames observed.",
    ["provider", "frame_type"],
    registry=registry,
)


def record_request(
    provider: str,
    endpoint: str,
    stream: bool,
    status: int,
    duration_s: float,
) -> None:
    """Record a completed request in both histogram and counter."""
    stream_label = "true" if stream else "false"
    status_label = str(status)
    labels = {
        "provider": provider,
        "endpoint": endpoint,
        "stream": stream_label,
        "status": status_label,
    }
    REQUEST_DURATION.labels(**labels).observe(duration_s)
    REQUEST_TOTAL.labels(**labels).inc()


def sync_pool_metrics(provider: str, pool: Any) -> None:
    """Push current key-pool state into the gauges (call periodically)."""
    for info in pool._keys:
        KEY_STATE.labels(
            provider=provider,
            key_index=str(info.index),
            state=info.state.name,
        ).set(1)
        # Reset other states to 0 for this key
        for state in ("HEALTHY", "COOLING", "SUSPENDED"):
            if state != info.state.name:
                KEY_STATE.labels(
                    provider=provider,
                    key_index=str(info.index),
                    state=state,
                ).set(0)
        KEY_IN_FLIGHT.labels(
            provider=provider, key_index=str(info.index)
        ).set(info.in_flight)
        remaining = max(0.0, info.cooldown_until - time.monotonic())
        KEY_COOLDOWN_REMAINING.labels(
            provider=provider, key_index=str(info.index)
        ).set(remaining)


_last_published_trips: Dict[str, int] = {}


def sync_circuit_metrics(provider: str, breaker_stats: dict) -> None:
    """Push circuit breaker state and trip count into the gauges.

    The trip counter used to be declared and exported but never incremented,
    so ``atlas_circuit_trips_total`` read 0 forever — a metric that lies,
    indistinguishable from "the breaker never opened". The count exists in the
    same ``breaker_stats`` dict (``total_trips``, also exposed by
    /health/circuit), so it is published here alongside the state.

    A prometheus Counter only has ``.inc()``, so the delta against the last
    published value is what gets added; a Counter that is reset by setting
    would not behave like a counter at all.
    """
    state_map = {"closed": 0, "open": 1, "half_open": 2}
    CIRCUIT_STATE.labels(provider=provider).set(
        state_map.get(breaker_stats.get("state", "closed"), 0)
    )

    trips = int(breaker_stats.get("total_trips", 0) or 0)
    first_time = provider not in _last_published_trips
    previous = _last_published_trips.get(provider, 0)
    if trips > previous:
        CIRCUIT_TRIPS.labels(provider=provider).inc(trips - previous)
    elif first_time:
        # A prometheus_counter does not export a series until something is
        # incremented, so without this the trips series is ABSENT — not 0 —
        # until the breaker opens for the first time. An absent series is
        # indistinguishable from a deleted metric in a dashboard, so it is
        # seeded at 0 on the first sync.
        CIRCUIT_TRIPS.labels(provider=provider).inc(0)
    # If the breaker stats were reset (restart), re-baseline rather than
    # reporting a negative delta — a counter cannot go backwards.
    _last_published_trips[provider] = trips


def record_cache_op(op: str, result: str = "ok") -> None:
    CACHE_OPS.labels(op=op, result=result).inc()


def record_stream_frame(provider: str, frame_type: str = "delta") -> None:
    STREAM_FRAMES.labels(provider=provider, frame_type=frame_type).inc()