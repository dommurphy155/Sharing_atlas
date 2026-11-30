"""Request inspector routes (Feature #10).

Read-only, session-gated, rate-limited. Replays a recorded request through
the proxy by POSTing the stored body back to /v1/chat/completions, tagging
the original row with its replay source.

Deliberately *not* mounted at /api/* for anything that mutates state without
auth: every handler calls require_session() first, and the destructive
clear() also requires reauth with the admin password.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, HTTPException, Request

from ..deps import require_session, rate_limit, require_reauth
from ..services import inspector_client

router = APIRouter(prefix="/api", tags=["inspector"])


def _unreachable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="Proxy unreachable — is atlas-proxy running?",
    )


@router.get("/inspector/requests")
def list_requests(
    request: Request,
    provider: Optional[str] = None,
    status: Optional[int] = None,
    harness: Optional[str] = None,
    namespace: Optional[str] = None,
    model: Optional[str] = None,
    endpoint: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    require_session(request)
    rate_limit(request, 60, window=60)
    data = inspector_client.requests(
        provider=provider, status=status, harness=harness, namespace=namespace,
        model=model, endpoint=endpoint, limit=limit, offset=offset,
    )
    if data is None:
        raise _unreachable()
    return data


@router.get("/inspector/stats")
def inspector_stats(request: Request) -> dict:
    require_session(request)
    rate_limit(request, 30, window=60)
    data = inspector_client.stats()
    if data is None:
        raise _unreachable()
    return data


@router.get("/inspector/request-log")
def request_log(
    request: Request,
    provider: Optional[str] = None,
    status: Optional[int] = None,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """Analytics request log (proxy REQUEST_LOG JSONL), newest first.

    Read-only like the rest of the inspector surface. When the proxy runs
    without REQUEST_LOG the payload comes back with status "disabled" and
    empty entries — surfaced to the user, not hidden.
    """
    require_session(request)
    rate_limit(request, 60, window=60)
    data = inspector_client.request_log(
        provider=provider, status=status, limit=limit, offset=offset,
    )
    if data is None:
        raise _unreachable()
    return data


@router.get("/inspector/requests/{request_id}")
def request_detail(request: Request, request_id: str) -> dict:
    require_session(request)
    rate_limit(request, 60, window=60)
    data = inspector_client.detail(request_id)
    if data is None:
        raise _unreachable()
    if "error" in data:
        raise HTTPException(status_code=404, detail="No such recorded request")
    return data


@router.delete("/inspector/requests")
def clear_requests(
    request: Request,
    payload: dict = Body(default={}),
) -> dict:
    """Drop all recorded requests. Requires session + admin password reauth."""
    require_session(request)
    rate_limit(request, 10, window=60)  # destructive — tighter limit
    if not require_reauth(request, str(payload.get("password", ""))):
        raise HTTPException(status_code=403, detail="Re-authentication failed")
    data = inspector_client.clear()
    if data is None:
        raise _unreachable()
    return data