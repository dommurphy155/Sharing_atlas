"""Inspector proxy client — wraps the proxy's /admin/requests endpoints.

The dashboard is a separate process, so inspector data is read over HTTP.
Every function returns None on failure rather than raising: the proxy being
down must degrade the inspector panel, not break the dashboard.
"""
from __future__ import annotations

import httpx

from ..config import PROXY_BASE


def _get(path: str, timeout: float = 5.0, params: dict | None = None):
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.get(f"{PROXY_BASE}{path}", params=params or {})
            r.raise_for_status()
            return r.json()
    except Exception:
        return None


def _delete(path: str, timeout: float = 5.0):
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.delete(f"{PROXY_BASE}{path}")
            r.raise_for_status()
            return r.json()
    except Exception:
        return None


def requests(
    *,
    provider: str | None = None,
    status: int | None = None,
    harness: str | None = None,
    namespace: str | None = None,
    model: str | None = None,
    endpoint: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict | None:
    params = {k: v for k, v in {
        "provider": provider, "status": status, "harness": harness,
        "namespace": namespace, "model": model, "endpoint": endpoint,
        "limit": limit, "offset": offset,
    }.items() if v is not None}
    return _get("/admin/requests", params=params)


def stats() -> dict | None:
    return _get("/admin/requests/stats")


def detail(request_id: str) -> dict | None:
    return _get(f"/admin/requests/{request_id}")


def request_log(
    *,
    provider: str | None = None,
    status: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict | None:
    """Analytics request log (proxy REQUEST_LOG JSONL).

    Returns {"status": "disabled", ...} when the proxy runs without
    REQUEST_LOG — the caller should render an explicit "disabled" note.
    """
    params = {k: v for k, v in {
        "provider": provider, "status": status,
        "limit": limit, "offset": offset,
    }.items() if v is not None}
    return _get("/admin/request-log", params=params)


def clear() -> dict | None:
    return _delete("/admin/requests")