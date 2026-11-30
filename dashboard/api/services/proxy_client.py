"""Proxy client — live state from the running proxy over HTTP.

Dashboard is independent: if the proxy is down this returns a clean
'unreachable' state rather than raising.
"""
from __future__ import annotations

import httpx

from ..config import PROXY_BASE


def _get(path: str, timeout: float = 3.0):
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.get(f"{PROXY_BASE}{path}")
            r.raise_for_status()
            return r.json()
    except Exception:
        return None


def health() -> dict | None:
    return _get("/health")


def key_health() -> dict | None:
    return _get("/health/keys")


def stats() -> dict | None:
    return _get("/stats")


def root_info() -> dict | None:
    return _get("/")


def live_summary() -> dict:
    """Aggregated status for the overview — never fabricates numbers.

    Deliberately omits per-key detail: the overview polls every few seconds and
    1000+ key records per poll is wasted bandwidth. /health/keys serves detail.
    """
    h = health()
    kh = key_health()
    root = root_info()
    reachable = h is not None
    # /health/keys nests the per-provider summary under providers.<name>.summary
    # — there is no top-level "summary" key. Reading one fell through to
    # /health's keys dict, which carries total/healthy only, so cooling,
    # suspended and in_flight read 0 on the Overview/Live strips even with a
    # full pool. Aggregate every provider's summary instead.
    providers = (kh or {}).get("providers") or {}
    if providers:
        keys_summary = {}
        for prov in providers.values():
            summary = prov.get("summary") or {}
            for field in ("total", "healthy", "cooling", "suspended", "in_flight"):
                keys_summary[field] = keys_summary.get(field, 0) + summary.get(field, 0)
    else:
        keys_summary = (h or {}).get("keys") or {}
    return {
        "reachable": reachable,
        "proxy": {
            "status": (h or {}).get("status", "unreachable"),
            "listen": (h or {}).get("listen", ""),
        },
        "keys": {
            "total": keys_summary.get("total", 0),
            "healthy": keys_summary.get("healthy", 0),
            "cooling": keys_summary.get("cooling", 0),
            "suspended": keys_summary.get("suspended", 0),
            "in_flight": keys_summary.get("in_flight", 0),
        },
        "service": (root or {}).get("service", "Atlas Proxy"),
        "version": (root or {}).get("version", ""),
        "provider": (root or {}).get("provider", ""),
        "default_model": (root or {}).get("default_model", ""),
    }
