"""Streaming response cache — semantic deduplication of upstream responses.

Caches the full SSE frame sequence for a request keyed by a hash of the
normalized request (messages, model, provider, temperature). Replaying a
cached stream avoids burning upstream keys and credits on identical
prompts — common in CI, code-review bots, and repeated /compact turns.

The cache stores raw upstream *OpenAI-format* SSE frames, so replay works
through every translation path untouched (chat/completions, /messages,
/responses all consume the same frames).

Config (all optional, defaults shown):
    ATLAS_CACHE_ENABLED          0        set to 1 to enable
    ATLAS_CACHE_TTL_SECONDS      3600     entry lifetime
    ATLAS_CACHE_MAX_ENTRIES      1000     LRU cap
    ATLAS_CACHE_REPLAY_SPEED     0        ms delay between frames (0 = as fast as possible)
    ATLAS_CACHE_HASH_FIELDS      messages,model,temperature,stream
                                   which body fields participate in the cache key

State is exposed via /health/cache. `Cache-Control: no-cache` on the
request bypasses both lookup and store.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from .config import _env_bool, _env_float, _env_int, _env, get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Cache key
# ---------------------------------------------------------------------------

def _canonical(obj: Any) -> str:
    """Deterministic JSON with sorted keys for stable hashing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def build_cache_key(body: Dict[str, Any], provider: str, hash_fields: List[str]) -> str:
    """Build a stable cache key from the request body.

    Only fields listed in ``hash_fields`` participate, so unrelated fields
    (request ids, metadata, timestamps) never fragment the cache.
    """
    parts: Dict[str, Any] = {}
    for field in hash_fields:
        if field == "provider":
            parts["provider"] = provider
        elif field in body:
            parts[field] = body[field]
    # Provider always participates: the same prompt on different providers
    # must not collide.
    parts["provider"] = provider
    raw = _canonical(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class StreamCache:
    """Thread-safe LRU + TTL cache of raw upstream SSE frames."""

    def __init__(self) -> None:
        self.enabled = _env_bool("ATLAS_CACHE_ENABLED", False)
        self.ttl_s = _env_float("ATLAS_CACHE_TTL_SECONDS", 3600.0)
        self.max_entries = max(1, _env_int("ATLAS_CACHE_MAX_ENTRIES", 1000))
        self.replay_delay_ms = max(0, _env_float("ATLAS_CACHE_REPLAY_SPEED", 0.0))
        self.hash_fields = [
            f.strip()
            for f in _env(
                "ATLAS_CACHE_HASH_FIELDS",
                "messages,model,temperature,stream",
            ).split(",")
            if f.strip()
        ]
        self._lock = threading.Lock()
        self._store: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._stores = 0
        self._evictions = 0

    # -- key ----------------------------------------------------------------

    def key_for(self, body: Dict[str, Any], provider: str) -> str:
        return build_cache_key(body, provider, self.hash_fields)

    # -- lookup / store -----------------------------------------------------

    def get(self, key: str) -> Optional[List[bytes]]:
        """Return the cached frames for *key*, or None on miss/expiry."""
        if not self.enabled:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None
            if now - entry["ts"] > self.ttl_s:
                del self._store[key]
                self._misses += 1
                return None
            self._store.move_to_end(key)
            self._hits += 1
            return list(entry["frames"])

    def put(self, key: str, frames: List[bytes],
            model: Optional[str] = None) -> None:
        """Store *frames* under *key*, evicting the LRU entry when at cap.

        *model* (the model that actually produced the frames — the enforced
        one, not the client-requested one) is recorded so ``invalidate_model``
        can target it: a config, transform or default-model change must not
        leave stale frames that replay an old shape for a live model.
        """
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = {"ts": now, "frames": list(frames),
                                "_model": model}
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)
                self._evictions += 1
            self._stores += 1

    def invalidate_model(self, model: str) -> int:
        """Drop entries built from a different model (config change safety)."""
        with self._lock:
            doomed = [k for k, e in self._store.items() if e.get("_model") == model]
            for k in doomed:
                del self._store[k]
            return len(doomed)

    def clear(self) -> int:
        with self._lock:
            n = len(self._store)
            self._store.clear()
            return n

    # -- introspection ------------------------------------------------------

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.enabled,
                "entries": len(self._store),
                "max_entries": self.max_entries,
                "ttl_seconds": self.ttl_s,
                "replay_delay_ms": self.replay_delay_ms,
                "hash_fields": self.hash_fields,
                "hits": self._hits,
                "misses": self._misses,
                "stores": self._stores,
                "evictions": self._evictions,
            }


# Global singleton — shared by all providers so an identical prompt is
# deduplicated regardless of which provider served it first.
cache = StreamCache()