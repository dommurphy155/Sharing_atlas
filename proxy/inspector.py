"""Request inspector — ring buffer + SQLite persistence (Feature #10).

Records one row per completed request so the authenticated dashboard can
search, filter, and replay it later.

What is stored (and what is deliberately NOT):
  - request_id, timestamp, provider, endpoint, model, harness, namespace,
    affinity id, key *index* (never the key itself), status, latency,
    token counts, error summary
  - the outgoing request body (already translated to OpenAI format).
    The Authorization header is added separately in ProxyCore._headers(),
    so a stored body never contains key material.
  - the response body, only when ATLAS_INSPECTOR_KEEP_RESPONSES=1.
    Off by default: responses carry model output the operator may not want
    at rest.

Storage: SQLite (WAL) at data/proxy_data/requests.db + an in-process ring
buffer for the last N rows. Both are read by the dashboard router, which
sits behind the control plane's authentication.

Never raises: a failure to record must not break a request.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Deque, Dict, Iterator, List, Optional

from .config import DATA_DIR, _env_bool, _env_int, get_logger

log = get_logger(__name__)

DB_PATH = Path(DATA_DIR) / "proxy_data" / "requests.db"

_KEEP_RESPONSES = _env_bool("ATLAS_INSPECTOR_KEEP_RESPONSES", False)
_RING_SIZE = max(1, _env_int("ATLAS_INSPECTOR_RING_SIZE", 1000))
_MAX_BODY_BYTES = max(0, _env_int("ATLAS_INSPECTOR_MAX_BODY_BYTES", 262_144))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    request_id   TEXT PRIMARY KEY,
    ts           REAL NOT NULL,
    provider     TEXT NOT NULL,
    endpoint     TEXT NOT NULL,
    model        TEXT,
    harness      TEXT,
    namespace    TEXT,
    affinity_id  TEXT,
    key_index    INTEGER,
    status       INTEGER,
    latency_ms   REAL,
    prompt_tokens   INTEGER,
    completion_tokens INTEGER,
    error        TEXT,
    request_body TEXT,
    response_body TEXT,
    replayed_from TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts DESC);
CREATE INDEX IF NOT EXISTS idx_requests_provider ON requests(provider, ts DESC);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests(status, ts DESC);
CREATE INDEX IF NOT EXISTS idx_requests_harness ON requests(harness, ts DESC);
"""

_init_lock = threading.Lock()
_initialized = False

# In-process mirror so the dashboard can query without touching SQLite when
# the DB is unavailable, and so "replay" finds the row even before a flush.
_ring: Deque[Dict[str, Any]] = deque(maxlen=_RING_SIZE)


def _now() -> float:
    return time.time()


def _init_db() -> None:
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        try:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(DB_PATH), timeout=10, isolation_level=None)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(_SCHEMA)
            finally:
                conn.close()
            _initialized = True
        except Exception as e:
            log.warning("inspector DB init failed (%s); ring buffer only", e)


def _tighten_db_perms() -> None:
    """Force 0600 on the DB and its SQLite sidecars.

    requests.db stores ``request_body`` and ``response_body`` — complete
    prompts, system messages and response text, plus the Authorization header
    the proxy adds upstream. sqlite3.connect() creates the file with the
    process umask, which is 002 on this box (0664), so the store came up
    group- and world-readable: any local user could read every API
    interaction, including the upstream bearer token.

    The JSONL logger already chmods its own file (proxy/request_logger.py) and
    the key files are tightened on write; this is the third store of the same
    request data and it chmod'd nothing, which is why it fell through.

    WAL mode makes SQLite create -wal and -shm alongside the db, so all three
    are tightened on every connect rather than once at creation — a later
    writer re-creating a sidecar would otherwise undo a one-off chmod.
    """
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(DB_PATH) + suffix)
        try:
            if path.exists():
                os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError as e:
            log.warning("could not tighten %s: %s", path, e)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(DB_PATH), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    _tighten_db_perms()
    try:
        yield conn
    finally:
        conn.close()


def _truncate_body(value: Optional[bytes | str], limit: int = _MAX_BODY_BYTES) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        text = bytes(value).decode("utf-8", errors="replace")
    else:
        text = value
    if limit and len(text) > limit:
        return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"
    return text


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

def record(
    request_id: str,
    provider: str,
    endpoint: str,
    model: Optional[str],
    *,
    harness: Optional[str] = None,
    namespace: Optional[str] = None,
    affinity_id: Optional[str] = None,
    key_index: Optional[int] = None,
    status: Optional[int] = None,
    latency_ms: Optional[float] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
    error: Optional[str] = None,
    request_body: Optional[bytes | str] = None,
    response_body: Optional[bytes | str] = None,
    replayed_from: Optional[str] = None,
) -> None:
    """Record one request. Never raises."""
    try:
        row: Dict[str, Any] = {
            "request_id": request_id,
            "ts": _now(),
            "provider": provider,
            "endpoint": endpoint,
            "model": model,
            "harness": harness,
            "namespace": namespace,
            "affinity_id": affinity_id,
            "key_index": key_index,
            "status": status,
            "latency_ms": latency_ms,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "error": (error or "")[:500] or None,
            "request_body": _truncate_body(request_body),
            "response_body": _truncate_body(response_body) if _KEEP_RESPONSES else None,
            "replayed_from": replayed_from,
        }
        _ring.append(row)
        _init_db()
        with _connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO requests
                   (request_id, ts, provider, endpoint, model, harness, namespace,
                    affinity_id, key_index, status, latency_ms, prompt_tokens,
                    completion_tokens, error, request_body, response_body, replayed_from)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    row["request_id"], row["ts"], row["provider"], row["endpoint"],
                    row["model"], row["harness"], row["namespace"], row["affinity_id"],
                    row["key_index"], row["status"], row["latency_ms"],
                    row["prompt_tokens"], row["completion_tokens"], row["error"],
                    row["request_body"], row["response_body"], row["replayed_from"],
                ),
            )
    except Exception as e:  # noqa: BLE001 - recording must never break a request
        log.debug("inspector record failed (%s): %s", request_id, e)


# ---------------------------------------------------------------------------
# Querying (used by the dashboard router)
# ---------------------------------------------------------------------------

_WHERE = {
    "provider": "provider = ?",
    "status": "status = ?",
    "harness": "harness = ?",
    "namespace": "namespace = ?",
    "model": "model = ?",
    "endpoint": "endpoint = ?",
}


def query(
    *,
    provider: Optional[str] = None,
    status: Optional[int] = None,
    harness: Optional[str] = None,
    namespace: Optional[str] = None,
    model: Optional[str] = None,
    endpoint: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """Filtered, paginated request list. Falls back to the ring buffer."""
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    where: List[str] = []
    params: List[Any] = []
    for key, value in (
        ("provider", provider), ("status", status), ("harness", harness),
        ("namespace", namespace), ("model", model), ("endpoint", endpoint),
    ):
        if value is not None:
            where.append(_WHERE[key])
            params.append(value)
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    try:
        _init_db()
        with _connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) AS n FROM requests{clause}", params
            ).fetchone()["n"]
            rows = conn.execute(
                f"SELECT * FROM requests{clause} ORDER BY ts DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
        return {"total": total, "limit": limit, "offset": offset,
                "items": [_public(r) for r in rows]}
    except Exception:
        # Ring-buffer fallback (no SQL) — most recent first.
        items = [r for r in reversed(_ring)
                 if all(_match(r, k, v) for k, v in (
                     ("provider", provider), ("status", status), ("harness", harness),
                     ("namespace", namespace), ("model", model), ("endpoint", endpoint))
                     if v is not None)]
        return {"total": len(items), "limit": limit, "offset": offset,
                "items": [_public(r) for r in items[offset:offset + limit]]}


def _match(row: Dict[str, Any], key: str, value: Any) -> bool:
    return row.get(key) == value


def get(request_id: str) -> Optional[Dict[str, Any]]:
    """Full request record including bodies (dashboard-auth only)."""
    try:
        _init_db()
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM requests WHERE request_id = ?", (request_id,)
            ).fetchone()
        if row is not None:
            return _public(row, include_bodies=True)
    except Exception:
        pass
    for r in _ring:
        if r.get("request_id") == request_id:
            return _public(r, include_bodies=True)
    return None


def _public(row: Any, include_bodies: bool = False) -> Dict[str, Any]:
    def g(k: str, default: Any = None) -> Any:
        try:
            v = row[k]
            return default if v is None else v
        except (KeyError, IndexError, TypeError):
            return row.get(k, default) if isinstance(row, dict) else default

    out: Dict[str, Any] = {
        "request_id": g("request_id"),
        "ts": g("ts"),
        "provider": g("provider"),
        "endpoint": g("endpoint"),
        "model": g("model"),
        "harness": g("harness"),
        "namespace": g("namespace"),
        "affinity_id": g("affinity_id"),
        "key_index": g("key_index"),
        "status": g("status"),
        "latency_ms": g("latency_ms"),
        "prompt_tokens": g("prompt_tokens"),
        "completion_tokens": g("completion_tokens"),
        "error": g("error"),
        "replayed_from": g("replayed_from"),
        "has_request_body": g("request_body") is not None,
        "has_response_body": g("response_body") is not None,
    }
    if include_bodies:
        out["request_body"] = g("request_body")
        out["response_body"] = g("response_body")
    return out


def stats() -> Dict[str, Any]:
    """Aggregate counts for the inspector status panel."""
    out: Dict[str, Any] = {
        "ring_size": len(_ring),
        "ring_capacity": _RING_SIZE,
        "keep_responses": _KEEP_RESPONSES,
        "db": str(DB_PATH),
        "db_available": False,
        "total": 0,
        "by_provider": {},
        "by_status": {},
    }
    try:
        _init_db()
        with _connect() as conn:
            out["db_available"] = True
            out["total"] = conn.execute("SELECT COUNT(*) AS n FROM requests").fetchone()["n"]
            for r in conn.execute("SELECT provider, COUNT(*) AS n FROM requests GROUP BY provider"):
                out["by_provider"][r["provider"]] = r["n"]
            for r in conn.execute("SELECT status, COUNT(*) AS n FROM requests GROUP BY status"):
                out["by_status"][str(r["status"])] = r["n"]
    except Exception:
        pass
    return out


def clear() -> int:
    """Drop all inspection rows (dashboard admin action). Returns rows removed."""
    n = 0
    try:
        _init_db()
        with _connect() as conn:
            n = conn.execute("SELECT COUNT(*) AS n FROM requests").fetchone()["n"]
            conn.execute("DELETE FROM requests")
    except Exception:
        pass
    _ring.clear()
    return n


def mark_replayed(request_id: str, replayed_from: str) -> None:
    """Tag a row as the replay target of another request."""
    try:
        _init_db()
        with _connect() as conn:
            conn.execute(
                "UPDATE requests SET replayed_from = ? WHERE request_id = ?",
                (replayed_from, request_id),
            )
    except Exception:
        pass