"""Multi-tenant API key namespaces.

Isolates each tenant's key sub-pool, rate limits, and usage tracking behind
a namespace id. The namespace is selected per request by the
``X-Atlas-Namespace`` header; when absent, the request uses the global pool
(backward compatible — existing clients are unaffected).

A namespace is configured in ``data/proxy_data/namespaces.json``:

    {
      "ci": {
        "provider": "openrouter",
        "keys": ["sk-or-v1-aaa…", "sk-or-v1-bbb…"],
        "rate_limit_rpm": 60,
        "rate_limit_tpm": 100000
      },
      "team-alpha": {
        "provider": "openrouter",
        "keys_file": "/some/path/keys.txt",
        "rate_limit_rpm": 300
      }
    }

Keys may be inline in ``keys`` or loaded from ``keys_file``. Rate limits are
enforced per namespace with a sliding one-minute window; when a limit is hit
the request is rejected with 429 before any key is touched.

Hot-reloaded on file change. Introspection via ``GET /health/namespaces``
and the ``?namespace=<name>`` filter on /health/keys and /metrics.

Secrets: keys are never included in any stats output — only counts.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import DATA_DIR, get_logger
from .keypool import KeyPool, load_keys

log = get_logger(__name__)

NAMESPACES_FILE = Path(DATA_DIR) / "proxy_data" / "namespaces.json"

_MISSING = object()


@dataclasses.dataclass
class Namespace:
    """A single tenant: its own key pool plus optional rate limits."""

    name: str
    provider: str
    pool: KeyPool
    rate_limit_rpm: int = 0          # 0 = unlimited
    rate_limit_tpm: int = 0          # 0 = unlimited
    keys_file: Optional[str] = None
    # Populated by main.py: a ProxyCore whose pool is this namespace's pool
    # and whose httpx client is shared with the provider's core. None until
    # wired, in which case routes fall back to the provider's core.
    core: Any = None

    # Sliding-window counters (monotonic timestamps / token counts).
    _requests: List[float] = dataclasses.field(default_factory=list)
    _tokens: List[tuple[float, int]] = dataclasses.field(default_factory=list)
    _total_requests: int = 0
    _total_tokens: int = 0

    # -- rate limit ---------------------------------------------------------

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        self._requests = [t for t in self._requests if t > cutoff]
        self._tokens = [(t, n) for t, n in self._tokens if t > cutoff]

    def check_rate_limit(self) -> tuple[bool, str]:
        """Return (allowed, reason). Does not record the request — call
        :meth:`record_usage` once the request is accepted."""
        if self.rate_limit_rpm <= 0 and self.rate_limit_tpm <= 0:
            return True, ""
        now = time.monotonic()
        self._prune(now)
        rpm = len(self._requests)
        tpm = sum(n for _, n in self._tokens)
        if self.rate_limit_rpm and rpm >= self.rate_limit_rpm:
            return False, f"rate limit exceeded: {rpm}/{self.rate_limit_rpm} requests/min"
        if self.rate_limit_tpm and tpm >= self.rate_limit_tpm:
            return False, f"rate limit exceeded: {tpm}/{self.rate_limit_tpm} tokens/min"
        return True, ""

    def record_usage(self, tokens: int = 0) -> None:
        now = time.monotonic()
        self._requests.append(now)
        if tokens:
            self._tokens.append((now, int(tokens)))
        self._total_requests += 1
        self._total_tokens += int(tokens)

    # -- stats --------------------------------------------------------------

    def get_stats(self) -> Dict[str, Any]:
        now = time.monotonic()
        self._prune(now)
        s = self.pool.stats()
        return {
            "provider": self.provider,
            "keys_total": s["total"],
            "keys_healthy": s["healthy"],
            "rate_limit_rpm": self.rate_limit_rpm,
            "rate_limit_tpm": self.rate_limit_tpm,
            "rpm_current": len(self._requests),
            "tpm_current": sum(n for _, n in self._tokens),
            "keys_file": self.keys_file,
            "total_requests": self._total_requests,
            "total_tokens": self._total_tokens,
        }


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class NamespaceRegistry:
    """Owns all namespaces and resolves them per request."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.namespaces: Dict[str, Namespace] = {}

    # -- loading ------------------------------------------------------------

    async def reload(self) -> bool:
        """Reload namespaces.json if it changed. Returns True on change."""
        try:
            mtime = NAMESPACES_FILE.stat().st_mtime if NAMESPACES_FILE.exists() else 0.0
        except OSError:
            mtime = 0.0
        current_mtime = getattr(self, "_mtime", 0.0)
        if mtime and mtime == current_mtime:
            return False

        data = self._load_file()
        if data is None:
            return False

        async with self._lock:
            old = self.namespaces
            new: Dict[str, Namespace] = {}
            for name, spec in (data.get("namespaces") or {}).items():
                if not isinstance(spec, dict):
                    log.warning("namespaces.json: entry '%s' is not an object", name)
                    continue
                provider = spec.get("provider", "openrouter")

                keys: List[str] = []
                inline = spec.get("keys")
                if isinstance(inline, list):
                    keys.extend(str(k) for k in inline if k)
                kf = spec.get("keys_file")
                if kf:
                    try:
                        keys.extend(load_keys(str(kf)))
                    except Exception as e:
                        log.warning("namespaces.json: failed to read keys_file for '%s': %s", name, e)

                # Reuse the existing pool when the key set is unchanged so
                # in-flight accounting and cooldowns survive a reload.
                prev = old.get(name)
                same = (
                    prev is not None
                    and prev.provider == provider
                    and [k.key for k in prev.pool._keys] == keys
                )
                mode = "full_sticky" if provider == "huggingface" else "partial_sticky"
                pool = prev.pool if same else (KeyPool(keys, mode=mode) if keys else KeyPool([], mode=mode))

                new[name] = Namespace(
                    name=name,
                    provider=provider,
                    pool=pool,
                    rate_limit_rpm=int(spec.get("rate_limit_rpm") or 0),
                    rate_limit_tpm=int(spec.get("rate_limit_tpm") or 0),
                    keys_file=str(kf) if kf else None,
                )
            self.namespaces = new
            self._mtime = mtime
            log.info("Namespaces loaded: %s", ", ".join(sorted(new)) or "(none)")
            return True

    def _load_file(self) -> Optional[Dict[str, Any]]:
        if not NAMESPACES_FILE.is_file():
            return None
        try:
            data = json.loads(NAMESPACES_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                log.warning("namespaces.json: expected an object, got %s", type(data).__name__)
                return None
            # Tolerate a bare {name: spec} mapping as well as {"namespaces": {...}}.
            if "namespaces" not in data:
                data = {"namespaces": data}
            return data
        except Exception as e:
            log.warning("Failed to load namespaces.json: %s", e)
            return None

    # -- resolution ---------------------------------------------------------

    def get(self, name: str) -> Optional[Namespace]:
        return self.namespaces.get(name)

    def exists(self, name: str) -> bool:
        return name in self.namespaces

    def names(self) -> List[str]:
        return sorted(self.namespaces)

    # -- stats --------------------------------------------------------------

    def get_all_stats(self) -> Dict[str, Any]:
        return {n: ns.get_stats() for n, ns in sorted(self.namespaces.items())}


# Global singleton.
registry = NamespaceRegistry()


async def reload_namespaces() -> bool:
    return await registry.reload()