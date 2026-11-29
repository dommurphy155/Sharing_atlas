"""Key health prober — proactive upstream health checks.

Runs a background loop that hits the provider's `/models` (or a configured
probe URL) with each key in rotation. A key that fails the probe is marked
unhealthy *before* it is handed to a real request, so users never see the
failure.

A reserve pool of keys is promoted into rotation when the number of healthy
keys drops below a threshold, giving zero-downtime recovery from mass key
invalidation.

Config (all optional, defaults shown):
    ATLAS_HEALTH_PROBE_ENABLED      0       set to 1 to enable
    ATLAS_HEALTH_PROBE_INTERVAL     60.0    seconds between probe rounds
    ATLAS_HEALTH_PROBE_TIMEOUT      10.0    per-request timeout
    ATLAS_HEALTH_PROBE_CONCURRENCY  4       keys probed concurrently
    ATLAS_MIN_HEALTHY_KEYS          3       promote from reserve below this
    ATLAS_RESERVE_KEYS_FILE         ""      reserve key file path

State is exposed via /health/probe.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from typing import Dict, List, Optional

import httpx

from .config import _env_bool, _env_float, _env_int, _env, get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class ProbeConfig:
    enabled: bool = False
    interval_s: float = 60.0
    timeout_s: float = 10.0
    concurrency: int = 4
    min_healthy_keys: int = 3
    reserve_key_file: str = ""

    @classmethod
    def from_env(cls) -> "ProbeConfig":
        return cls(
            enabled=_env_bool("ATLAS_HEALTH_PROBE_ENABLED", False),
            interval_s=_env_float("ATLAS_HEALTH_PROBE_INTERVAL", 60.0),
            timeout_s=_env_float("ATLAS_HEALTH_PROBE_TIMEOUT", 10.0),
            concurrency=max(1, _env_int("ATLAS_HEALTH_PROBE_CONCURRENCY", 4)),
            min_healthy_keys=max(0, _env_int("ATLAS_MIN_HEALTHY_KEYS", 3)),
            reserve_key_file=_env("ATLAS_RESERVE_KEYS_FILE", ""),
        )


# ---------------------------------------------------------------------------
# Prober
# ---------------------------------------------------------------------------

class KeyProber:
    """Background prober for one provider's key pool."""

    def __init__(self, provider: str, models_url: str, client: httpx.AsyncClient):
        self.provider = provider
        self.models_url = models_url
        self.client = client
        self.config = ProbeConfig.from_env()
        self._task: Optional[asyncio.Task] = None
        self._last_round: Optional[Dict[str, object]] = None
        self._rounds: int = 0

    async def start(self) -> None:
        if not self.config.enabled:
            log.info(
                "Key health probe disabled for %s (set ATLAS_HEALTH_PROBE_ENABLED=1)",
                self.provider,
            )
            return
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def probe_once(self) -> Dict[str, object]:
        """Run a single probe round over the pool. Returns a summary dict."""
        # Imported lazily so this module has no hard dependency on routes.
        from . import routes

        core = routes.proxies.get(self.provider)
        if core is None:
            return {"status": "skipped", "reason": "provider not loaded"}

        pool = core.pool
        keys = list(getattr(pool, "_keys", []))
        if not keys:
            return {"status": "skipped", "reason": "pool empty", "probed": 0}

        sem = asyncio.Semaphore(self.config.concurrency)
        results: List[Dict[str, object]] = []

        async def _probe(info) -> None:
            async with sem:
                key_idx = getattr(info, "index", None)
                ok = await self._probe_key(getattr(info, "key", ""))
                if not ok and key_idx is not None:
                    # 599 = transport-level failure, triggers the pool's
                    # existing cooldown/suspend bookkeeping.
                    await pool.mark_error(key_idx, 599)
                elif ok and key_idx is not None:
                    await pool.mark_success(key_idx, 0.0)
                results.append({"key_index": key_idx, "ok": ok})

        await asyncio.gather(*[_probe(i) for i in keys], return_exceptions=True)

        self._rounds += 1
        summary = {
            "status": "ok",
            "provider": self.provider,
            "probed": len(results),
            "healthy": sum(1 for r in results if r.get("ok")),
            "unhealthy": sum(1 for r in results if not r.get("ok")),
            "rounds": self._rounds,
            "last_round_ts": time.time(),
        }
        self._last_round = summary
        return summary

    async def _probe_key(self, key: str) -> bool:
        try:
            resp = await self.client.get(
                self.models_url,
                headers={"Authorization": f"Bearer {key}"},
                timeout=self.config.timeout_s,
            )
            return resp.status_code < 500
        except (httpx.TimeoutException, httpx.TransportError):
            return False
        except Exception as e:  # noqa: BLE001 - prober must never crash the loop
            log.debug("probe unexpected error (%s): %s", self.provider, e)
            return False

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.config.interval_s)
                await self.probe_once()
                await self._maybe_promote_reserve()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                log.error("Key health probe loop error (%s): %s", self.provider, e)

    async def _maybe_promote_reserve(self) -> None:
        """Promote reserve keys into rotation when healthy count is too low."""
        if not self.config.reserve_key_file or self.config.min_healthy_keys <= 0:
            return

        from . import routes

        core = routes.proxies.get(self.provider)
        if core is None:
            return
        pool = core.pool
        healthy = sum(
            1 for i in getattr(pool, "_keys", [])
            if getattr(i, "state", None) is not None
            and i.state.name == "HEALTHY"
        )
        if healthy >= self.config.min_healthy_keys:
            return

        from .keypool import load_keys

        reserve = load_keys(self.config.reserve_key_file)
        existing = {getattr(i, "key", "") for i in getattr(pool, "_keys", [])}
        new = [k for k in reserve if k not in existing]
        if not new:
            return

        current = [i.key for i in getattr(pool, "_keys", [])]
        added, removed, kept = await pool.reload_keys(current + new)
        log.warning(
            "Promoted %d reserve key(s) for %s (healthy=%d < min=%d) → +%d/-%d/=%d",
            len(new), self.provider, healthy, self.config.min_healthy_keys,
            added, removed, kept,
        )

    def get_stats(self) -> Dict[str, object]:
        return {
            "provider": self.provider,
            "enabled": self.config.enabled,
            "interval_s": self.config.interval_s,
            "timeout_s": self.config.timeout_s,
            "concurrency": self.config.concurrency,
            "min_healthy_keys": self.config.min_healthy_keys,
            "reserve_key_file": self.config.reserve_key_file,
            "rounds": self._rounds,
            "last_round": self._last_round,
        }