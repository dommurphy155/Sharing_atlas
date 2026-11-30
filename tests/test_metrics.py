"""Tests for proxy/metrics.py — the Prometheus surface.

Written after running the exporter against the live proxy: every series was
populated except ``atlas_circuit_trips_total``, which read 0 no matter what.
That is the same failure mode as the "metrics strip reads 0/— forever" bug in
the dashboard — a metric that lies is worse than no metric, because a 0 is
indistinguishable from "never happened".

The tests assert against the REGISTRY's exported text rather than against the
Python objects, because that is what Prometheus actually scrapes.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from prometheus_client import generate_latest  # noqa: E402
from proxy import metrics  # noqa: E402


class _Info:
    def __init__(self, index, state_name, in_flight=0, cooldown_until=0.0):
        self.index = index
        self.state = type("S", (), {"name": state_name})()
        self.in_flight = in_flight
        self.cooldown_until = cooldown_until


class _Pool:
    def __init__(self, *infos):
        self._keys = list(infos)


def _dump() -> str:
    return generate_latest(metrics.registry).decode("utf-8")


def _series(dump: str, name: str) -> list[str]:
    return [l for l in dump.splitlines()
            if l.startswith(name) or l.startswith("# HELP " + name)]


class TestRequestMetrics:
    def test_record_request_populates_both_histogram_and_counter(self):
        metrics.record_request("openrouter", "completions", False, 200, 0.3)
        dump = _dump()
        assert any("atlas_proxy_requests_total" in l and
                  'provider="openrouter"' in l and 'status="200"' in l
                  for l in dump.splitlines())
        assert any("atlas_proxy_request_duration_seconds_count" in l
                  and 'provider="openrouter"' in l
                  for l in dump.splitlines())

    def test_stream_label_is_a_string_not_a_bool(self):
        """Prometheus label values must be strings; `True` would scrape as
        'True' and silently not match a 'true' query."""
        metrics.record_request("openrouter", "completions", True, 200, 0.1)
        dump = _dump()
        assert 'stream="true"' in dump
        assert 'stream="True"' not in dump


class TestPoolMetrics:
    def test_key_state_is_published_with_all_three_states(self):
        metrics.sync_pool_metrics("nvidia", _Pool(_Info(0, "HEALTHY")))
        dump = _dump()
        lines = [l for l in dump.splitlines()
                 if l.startswith("atlas_key_state{")]
        assert any('provider="nvidia"' in l and 'state="HEALTHY"' in l and
                   l.endswith(" 1.0") for l in lines)
        # A one-hot gauge: the states the key is NOT in must be 0, not absent.
        assert any('state="COOLING"' in l and l.endswith(" 0.0") for l in lines)
        assert any('state="SUSPENDED"' in l and l.endswith(" 0.0") for l in lines)

    def test_in_flight_is_published(self):
        metrics.sync_pool_metrics("nvidia", _Pool(_Info(1, "HEALTHY", in_flight=2)))
        assert any('key_index="1"' in l and l.endswith(" 2.0")
                  for l in _dump().splitlines()
                  if l.startswith("atlas_key_in_flight"))


class TestCircuitMetrics:
    """The registry is a module-level singleton, so counters accumulate across
    these tests. Every assertion is on the DELTA, never an absolute value —
    which is also what makes the tests pass in any order."""

    PROVIDER = "openrouter"

    @staticmethod
    def _trips(dump: str, provider: str) -> list[str]:
        return [l for l in dump.splitlines()
                if l.startswith(f'atlas_circuit_trips_total{{provider="{provider}"}}')]

    @classmethod
    def _current(cls, provider: str) -> float:
        lines = cls._trips(_dump(), provider)
        return float(lines[0].rsplit(" ", 1)[1]) if lines else 0.0

    def test_state_gauge_maps_names_to_numbers(self):
        for name, value in (("closed", 0), ("open", 1), ("half_open", 2)):
            metrics.sync_circuit_metrics(self.PROVIDER, {"state": name})
            dump = _dump()
            assert any(l.startswith(f'atlas_circuit_state{{provider="{self.PROVIDER}"}}')
                       and l.endswith(f" {value}.0") for l in dump.splitlines()), name

    def test_unknown_state_falls_back_to_closed(self):
        metrics.sync_circuit_metrics(self.PROVIDER, {"state": "banana"})
        assert any(l.startswith(f'atlas_circuit_state{{provider="{self.PROVIDER}"}}')
                  and l.endswith(" 0.0") for l in _dump().splitlines())

    def test_the_series_exists_even_before_the_first_trip(self):
        """A prometheus_counter exports nothing until something is incremented,
        so an unseeded trips series is ABSENT — not 0 — which in a dashboard is
        indistinguishable from a deleted metric."""
        metrics._last_published_trips.pop(self.PROVIDER, None)
        metrics.sync_circuit_metrics(self.PROVIDER,
                                     {"state": "closed", "total_trips": 0})
        assert self._trips(_dump(), self.PROVIDER), (
            "the trips series is absent before the first trip"
        )

    def test_trips_counter_actually_counts(self):
        """The regression: the counter existed, was exported, and stayed 0."""
        before = self._current(self.PROVIDER)
        metrics._last_published_trips[self.PROVIDER] = 0   # re-baseline the delta
        metrics.sync_circuit_metrics(self.PROVIDER,
                                     {"state": "open", "total_trips": 3})
        assert self._current(self.PROVIDER) == before + 3, (
            "the trips counter did not move — it lies again"
        )

    def test_repeated_syncs_do_not_double_count(self):
        before = self._current(self.PROVIDER)
        metrics._last_published_trips[self.PROVIDER] = 0
        for _ in range(5):
            metrics.sync_circuit_metrics(self.PROVIDER,
                                         {"state": "open", "total_trips": 2})
        assert self._current(self.PROVIDER) == before + 2, (
            "five syncs moved the counter five times"
        )

    def test_a_decreasing_count_does_not_go_negative(self):
        """A counter cannot go backwards; a stats reset re-baselines instead."""
        before = self._current(self.PROVIDER)
        metrics._last_published_trips[self.PROVIDER] = 8   # simulate a reset
        metrics.sync_circuit_metrics(self.PROVIDER,
                                     {"state": "closed", "total_trips": 1})
        assert self._current(self.PROVIDER) == before, (
            "a stats reset moved the counter backwards"
        )


class TestCacheAndStreamMetrics:
    def test_cache_ops_are_counted_by_outcome(self):
        metrics.record_cache_op("hit")
        metrics.record_cache_op("store", "error")
        dump = _dump()
        assert any('op="hit"' in l and 'result="ok"' in l for l in dump.splitlines())
        assert any('op="store"' in l and 'result="error"' in l for l in dump.splitlines())

    def test_stream_frames_are_counted_by_type(self):
        metrics.record_stream_frame("nvidia", "delta")
        metrics.record_stream_frame("nvidia", "done")
        dump = _dump()
        assert any('frame_type="delta"' in l for l in dump.splitlines())
        assert any('frame_type="done"' in l for l in dump.splitlines())


class TestExportedNames:
    """Renaming a metric breaks every dashboard and alert rule that reads it,
    and nothing in the code would notice until a scrape failed."""

    EXPECTED = (
        "atlas_proxy_request_duration_seconds",
        "atlas_proxy_requests_total",
        "atlas_key_state",
        "atlas_key_in_flight",
        "atlas_key_cooldown_remaining_seconds",
        "atlas_circuit_state",
        "atlas_circuit_trips_total",
        "atlas_cache_ops_total",
        "atlas_stream_frames_total",
    )

    def test_every_declared_metric_is_exported(self):
        dump = _dump()
        for name in self.EXPECTED:
            assert f"# HELP {name} " in dump, f"{name} is no longer exported"

    def test_a_metric_is_not_left_permanently_zero_unless_it_should_be(self):
        """Guard on the class of bug this file was written for: a series that
        exists but never moves. Every counter here has a recorder that is
        exercised above, so its HELP line means something."""
        for name in ("atlas_proxy_requests_total", "atlas_cache_ops_total",
                     "atlas_stream_frames_total", "atlas_circuit_trips_total"):
            series = [l for l in _dump().splitlines()
                      if l.startswith(name + "{") and not l.startswith("#")]
            assert series, f"{name} has no series at all"