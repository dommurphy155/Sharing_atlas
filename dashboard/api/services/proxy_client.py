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


_SUMMARY_FIELDS = ("total", "healthy", "cooling", "suspended", "in_flight")


def _aggregate_summary(providers: dict) -> dict:
    """Sum the given /health/keys provider summaries field-by-field."""
    out: dict = {}
    for prov in providers.values():
        summary = prov.get("summary") or {}
        for field in _SUMMARY_FIELDS:
            out[field] = out.get(field, 0) + summary.get(field, 0)
    return out


def aggregate_key_summary() -> dict:
    """Pool totals across every provider, from /health/keys.

    The endpoint nests per-provider summaries under ``providers.<name>.summary``
    — there is no top-level ``summary`` — so any direct read of one silently
    returns ``{}`` and every strip built on it reads 0.
    """
    return _aggregate_summary((key_health() or {}).get("providers") or {})


def all_key_details() -> list[dict]:
    """Every provider's per-key rows, flattened into one list."""
    providers = (key_health() or {}).get("providers") or {}
    return [d for p in providers.values() for d in p.get("keys", [])]


def provider_key_details(provider: str) -> list[dict]:
    """Per-key rows for ONE provider (each provider numbers its pool from 0,
    so consumers that join on the pool index must pick the right provider)."""
    providers = (key_health() or {}).get("providers") or {}
    return list((providers.get(provider) or {}).get("keys", []))


def live_summary() -> dict:
    """Aggregated status for the overview — never fabricates numbers.

    Deliberately omits per-key detail: the overview polls every few seconds and
    1000+ key records per poll is wasted bandwidth. /health/keys serves detail.
    """
    h = health()
    kh = key_health()
    root = root_info()
    reachable = h is not None
    providers = (kh or {}).get("providers") or {}
    keys_summary = _aggregate_summary(providers) or (h or {}).get("keys") or {}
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
