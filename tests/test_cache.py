"""Tests for the streaming response cache (Feature #8).

The bug these cover: ``put()`` never recorded the model on the entry, so
``invalidate_model()`` — which filters on ``entry["_model"]`` — matched zero
entries and always returned 0. Combined with the missing operator endpoint
(POST /admin/cache/invalidate), the invalidation path was dead code: nothing
could ever drop a cached model's frames.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from proxy.cache import StreamCache, build_cache_key  # noqa: E402


def _fresh_cache(monkeypatch, **env) -> StreamCache:
    monkeypatch.setenv("ATLAS_CACHE_ENABLED", "1")
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    return StreamCache()


def test_disabled_cache_never_stores_or_serves(monkeypatch):
    monkeypatch.delenv("ATLAS_CACHE_ENABLED", raising=False)
    c = StreamCache()
    assert c.enabled is False
    c.put("k", [b"frame"], model="m")
    assert c.get("k") is None
    assert c.get_stats()["stores"] == 0


def test_put_get_roundtrip(monkeypatch):
    c = _fresh_cache(monkeypatch)
    frames = [b"data: one\n\n", b"data: two\n\n"]
    c.put("k1", frames, model="model-a")
    got = c.get("k1")
    assert got == frames
    # a copy is returned — mutating it must not corrupt the store
    assert got is not None
    got.append(b"x")
    assert c.get("k1") == frames


def test_get_counts_hits_and_misses(monkeypatch):
    c = _fresh_cache(monkeypatch)
    c.get("nope")
    c.put("k", [b"f"], model="m")
    c.get("k")
    stats = c.get_stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1


def test_expired_entry_is_a_miss_and_dropped(monkeypatch):
    c = _fresh_cache(monkeypatch, ATLAS_CACHE_TTL_SECONDS="0.05")
    c.put("k", [b"f"], model="m")
    time.sleep(0.08)
    assert c.get("k") is None
    assert c.get_stats()["entries"] == 0


def test_lru_evicts_oldest(monkeypatch):
    c = _fresh_cache(monkeypatch, ATLAS_CACHE_MAX_ENTRIES="2")
    c.put("a", [b"a"], model="m")
    c.put("b", [b"b"], model="m")
    c.put("c", [b"c"], model="m")
    assert c.get("a") is None
    assert c.get("b") == [b"b"]
    assert c.get("c") == [b"c"]
    assert c.get_stats()["evictions"] == 1


def test_invalidate_model_drops_only_that_model(monkeypatch):
    """Regression: invalidate_model matched nothing because put() never
    stored the model, so the only invalidation path was a no-op."""
    c = _fresh_cache(monkeypatch)
    c.put("k1", [b"1"], model="model-a")
    c.put("k2", [b"2"], model="model-b")
    c.put("k3", [b"3"], model="model-a")
    dropped = c.invalidate_model("model-a")
    assert dropped == 2
    assert c.get("k1") is None
    assert c.get("k3") is None
    assert c.get("k2") == [b"2"]


def test_invalidate_model_unknown_model_is_zero(monkeypatch):
    c = _fresh_cache(monkeypatch)
    c.put("k1", [b"1"], model="model-a")
    assert c.invalidate_model("model-zzz") == 0
    assert c.get("k1") == [b"1"]


def test_clear_returns_count(monkeypatch):
    c = _fresh_cache(monkeypatch)
    c.put("a", [b"a"], model="m")
    c.put("b", [b"b"], model="m")
    assert c.clear() == 2
    assert c.get_stats()["entries"] == 0


def test_cache_key_is_provider_scoped_and_field_scoped():
    body = {"messages": [{"role": "user", "content": "hi"}],
            "model": "m", "temperature": 0.5, "stream": True,
            "request_id": "volatile"}
    fields = ["messages", "model", "temperature", "stream"]
    k1 = build_cache_key(dict(body), "openrouter", fields)
    # volatile fields must not fragment the cache
    k2 = build_cache_key({**body, "request_id": "other"}, "openrouter", fields)
    assert k1 == k2
    # provider always participates
    k3 = build_cache_key(dict(body), "nvidia", fields)
    assert k1 != k3


def test_cache_key_stable_across_key_order():
    fields = ["messages", "model"]
    a = {"messages": [{"role": "user", "content": "x"}], "model": "m"}
    b = {"model": "m", "messages": [{"content": "x", "role": "user"}]}
    assert build_cache_key(a, "openrouter", fields) == \
        build_cache_key(b, "openrouter", fields)