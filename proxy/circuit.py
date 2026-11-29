"""Circuit Breaker per Upstream Provider.

Protects upstream providers during outages by failing fast instead of
hammering a downed service. Each provider gets an independent breaker.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Optional

from .config import get_logger

log = get_logger(__name__)


class CircuitState(Enum):
    CLOSED = "closed"      # Normal operation, requests pass through
    OPEN = "open"          # Failing fast, requests rejected immediately
    HALF_OPEN = "half_open"  # Testing recovery with limited requests


@dataclass
class CircuitBreakerConfig:
    """Configuration for a circuit breaker."""
    failure_threshold: int = 10          # Failures in window to trip
    window_seconds: float = 60.0         # Sliding window for failure count
    recovery_timeout: float = 30.0       # Time in OPEN before HALF_OPEN
    half_open_requests: int = 3          # Successful requests in HALF_OPEN to close
    excluded_statuses: set[int] = field(default_factory=lambda: {400, 401, 403, 404, 422})
    # Client errors (4xx except 429) don't trip the breaker - they're not upstream failures


@dataclass
class CircuitBreakerStats:
    """Runtime statistics for a circuit breaker."""
    state: CircuitState = CircuitState.CLOSED
    failures: list[float] = field(default_factory=list)  # Timestamps of failures
    successes: list[float] = field(default_factory=list)  # Timestamps of successes (HALF_OPEN)
    last_state_change: float = field(default_factory=time.monotonic)
    total_trips: int = 0
    total_requests: int = 0
    rejected_requests: int = 0


class CircuitBreaker:
    """Circuit breaker for a single upstream provider."""

    def __init__(self, provider: str, config: Optional[CircuitBreakerConfig] = None):
        self.provider = provider
        self.config = config or CircuitBreakerConfig()
        self.stats = CircuitBreakerStats()
        self._lock = asyncio.Lock()

    def _now(self) -> float:
        return time.monotonic()

    def _clean_old_failures(self) -> None:
        """Remove failures outside the sliding window."""
        cutoff = self._now() - self.config.window_seconds
        self.stats.failures = [t for t in self.stats.failures if t > cutoff]

    def _clean_old_successes(self) -> None:
        """Remove successes outside recovery window (HALF_OPEN)."""
        cutoff = self._now() - self.config.recovery_timeout
        self.stats.successes = [t for t in self.stats.successes if t > cutoff]

    async def can_execute(self) -> bool:
        """Check if a request should be allowed through.

        Returns True if request can proceed, False if breaker is OPEN
        and should fail fast.
        """
        async with self._lock:
            self.stats.total_requests += 1
            now = self._now()

            if self.stats.state == CircuitState.CLOSED:
                return True

            if self.stats.state == CircuitState.OPEN:
                # Check if recovery timeout has elapsed
                if now - self.stats.last_state_change >= self.config.recovery_timeout:
                    await self._transition_to_half_open(now)
                    return True
                # Still in OPEN state - reject
                self.stats.rejected_requests += 1
                return False

            # HALF_OPEN - allow limited requests through
            if self.stats.state == CircuitState.HALF_OPEN:
                return True

            return True  # Should never reach here

    async def record_success(self) -> None:
        """Record a successful request."""
        async with self._lock:
            now = self._now()
            if self.stats.state == CircuitState.HALF_OPEN:
                self.stats.successes.append(now)
                self._clean_old_successes()
                if len(self.stats.successes) >= self.config.half_open_requests:
                    await self._transition_to_closed(now)

    async def record_failure(self, status: int) -> None:
        """Record a failed request.

        Only server errors (5xx) and 429 count as failures.
        Client errors (4xx except 429) are excluded.
        """
        if status in self.config.excluded_statuses:
            return

        async with self._lock:
            now = self._now()
            self.stats.failures.append(now)
            self._clean_old_failures()

            if self.stats.state == CircuitState.HALF_OPEN:
                # Any failure in HALF_OPEN trips back to OPEN
                await self._transition_to_open(now)
                return

            if self.stats.state == CircuitState.CLOSED:
                if len(self.stats.failures) >= self.config.failure_threshold:
                    await self._transition_to_open(now)

    async def _transition_to_open(self, now: float) -> None:
        """Transition from CLOSED or HALF_OPEN to OPEN."""
        if self.stats.state != CircuitState.OPEN:
            log.warning(
                "Circuit breaker OPEN for provider=%s (failures=%d/%d in %.0fs)",
                self.provider,
                len(self.stats.failures),
                self.config.failure_threshold,
                self.config.window_seconds,
            )
            self.stats.state = CircuitState.OPEN
            self.stats.last_state_change = now
            self.stats.total_trips += 1
            self.stats.successes.clear()

    async def _transition_to_half_open(self, now: float) -> None:
        """Transition from OPEN to HALF_OPEN."""
        log.info("Circuit breaker HALF_OPEN for provider=%s (probing recovery)", self.provider)
        self.stats.state = CircuitState.HALF_OPEN
        self.stats.last_state_change = now
        self.stats.successes.clear()
        self.stats.failures.clear()

    async def _transition_to_closed(self, now: float) -> None:
        """Transition from HALF_OPEN to CLOSED."""
        log.info("Circuit breaker CLOSED for provider=%s (recovered)", self.provider)
        self.stats.state = CircuitState.CLOSED
        self.stats.last_state_change = now
        self.stats.successes.clear()
        self.stats.failures.clear()

    def get_stats(self) -> Dict:
        """Return current stats for monitoring."""
        return {
            "provider": self.provider,
            "state": self.stats.state.value,
            "failures_in_window": len(self.stats.failures),
            "successes_in_half_open": len(self.stats.successes),
            "total_trips": self.stats.total_trips,
            "total_requests": self.stats.total_requests,
            "rejected_requests": self.stats.rejected_requests,
            "last_state_change": self.stats.last_state_change,
        }

    async def force_state(self, state: CircuitState) -> None:
        """Manually force breaker state (admin operation)."""
        async with self._lock:
            now = self._now()
            old_state = self.stats.state
            self.stats.state = state
            self.stats.last_state_change = now
            if state == CircuitState.CLOSED:
                self.stats.failures.clear()
                self.stats.successes.clear()
            elif state == CircuitState.OPEN:
                self.stats.successes.clear()
            elif state == CircuitState.HALF_OPEN:
                self.stats.successes.clear()
                self.stats.failures.clear()
            log.info("Circuit breaker force state: provider=%s %s -> %s",
                     self.provider, old_state.value, state.value)


class CircuitBreakerRegistry:
    """Manages circuit breakers for all providers."""

    def __init__(self):
        self._breakers: Dict[str, CircuitBreaker] = {}
        self._lock = asyncio.Lock()
        self._default_config = CircuitBreakerConfig()

    def _get_default_config(self) -> CircuitBreakerConfig:
        # Could be overridden by env vars in future
        return CircuitBreakerConfig()

    async def get_breaker(self, provider: str) -> CircuitBreaker:
        """Get or create a circuit breaker for a provider."""
        async with self._lock:
            if provider not in self._breakers:
                self._breakers[provider] = CircuitBreaker(provider, self._get_default_config())
            return self._breakers[provider]

    async def can_execute(self, provider: str) -> bool:
        """Check if request to provider can proceed."""
        breaker = await self.get_breaker(provider)
        return await breaker.can_execute()

    async def record_success(self, provider: str) -> None:
        """Record success for provider."""
        breaker = await self.get_breaker(provider)
        await breaker.record_success()

    async def record_failure(self, provider: str, status: int) -> None:
        """Record failure for provider."""
        breaker = await self.get_breaker(provider)
        await breaker.record_failure(status)

    async def get_all_stats(self) -> Dict[str, Dict]:
        """Get stats for all breakers."""
        result = {}
        for provider, breaker in self._breakers.items():
            result[provider] = breaker.get_stats()
        return result

    async def get_stats(self, provider: str) -> Dict:
        """Get stats for a specific provider."""
        breaker = await self.get_breaker(provider)
        return breaker.get_stats()

    async def get_state(self, provider: str) -> str:
        """Get the current state string for a provider's breaker."""
        breaker = await self.get_breaker(provider)
        return breaker.stats.state.value

    async def force_state(self, provider: str, state: CircuitState) -> None:
        """Force breaker state (admin)."""
        breaker = await self.get_breaker(provider)
        await breaker.force_state(state)


# Global registry instance
_circuit_registry: Optional[CircuitBreakerRegistry] = None


def get_circuit_registry() -> CircuitBreakerRegistry:
    """Get the global circuit breaker registry."""
    global _circuit_registry
    if _circuit_registry is None:
        _circuit_registry = CircuitBreakerRegistry()
    return _circuit_registry