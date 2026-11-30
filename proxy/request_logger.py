"""Request logging for analytics and debugging."""

import json
import os
import time
from pathlib import Path
from typing import Dict, Any, List, Optional

class RequestLogger:
    """Log requests to a JSONL file for analytics and debugging.
    
    Writes structured log entries that can be queried for:
    - Usage analytics per provider/model
    - Latency tracking and outliers
    - Error pattern analysis
    - Rate limiting analysis
    """
    
    def __init__(self, log_path: str):
        self.log_path = log_path
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        self._file = None
    
    def _open_file(self):
        """Lazily open file in append mode.

        chmod 0600 after opening: ``open(path, "a")`` creates with the process
        umask, which is 002 on this box, so the request log ended up
        group/world-readable (0664). Same class of bug as the key-file writers
        in proxy/config.py — the log holds client IPs and per-request traffic
        detail, which is not for other local accounts either. The mode is
        forced on every call because a file that already exists keeps its old
        mode.
        """
        if self._file is None and self.log_path:
            import os
            import stat
            self._file = open(self.log_path, "a", encoding="utf-8")
            try:
                os.chmod(self.log_path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
    
    def log_request(self, data: Dict[str, Any]) -> None:
        """Log a request entry.
        
        Args:
            data: Dict containing request metadata. Suggested fields:
                - provider: str (e.g., "openrouter", "huggingface", "nvidia")
                - model: str
                - client_ip: str (client IP address)
                - latency_ms: float (request latency in milliseconds)
                - status: int (HTTP response status code)
                - bytes: int (response size in bytes)
                - timestamp: int (Unix timestamp, auto-added if missing)
                - additional custom fields for analytics
        """
        if not self.log_path:
            return
            
        try:
            self._open_file()
            entry = {
                "timestamp": int(time.time()),
                "iso_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                **data
            }
            if self._file:
                self._file.write(json.dumps(entry, separators=(",", ":")) + "\n")
                self._file.flush()
        except Exception as e:
            # Never let logging errors affect request handling
            import logging
            logging.getLogger(__name__).debug("Request logging failed: %s", e)
    
    def close(self) -> None:
        """Close the log file handle."""
        if self._file:
            try:
                self._file.close()
            except Exception:
                pass
            finally:
                self._file = None
    
    def __enter__(self):
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


class RequestInspector:
    """Inspect and query logged request data.
    
    Provides methods to analyze request logs for operational insights.
    """
    
    def __init__(self, log_path: str):
        self.log_path = log_path
    
    def read_entries(self, limit: Optional[int] = None) -> list[Dict[str, Any]]:
        """Read entries from the log file.
        
        Args:
            limit: Maximum number of entries to return. None for all.
        
        Returns:
            List of parsed log entry dicts, newest last.
        """
        if not os.path.exists(self.log_path):
            return []
        
        entries = []
        with open(self.log_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    entries.append(entry)
                    if limit and len(entries) >= limit:
                        break
                except json.JSONDecodeError:
                    continue
        
        return entries
    
    def get_stats(self, limit: int = 100, entries: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Get aggregated statistics from the log.

        Args:
            limit: Max entries to read from the file when *entries* is None.
            entries: Pre-filtered entries (e.g. from a dashboard query).
                When given, *limit* is ignored — lets callers aggregate a
                filtered view without re-reading the file.

        Returns:
            Dict with counts, latencies, and error rates by provider/model.
        """
        if entries is None:
            entries = self.read_entries(limit)
        
        stats = {
            "total_requests": len(entries),
            "by_provider": {},
            "by_model": {},
            "status_counts": {},
            "avg_latency_ms": 0,
            "p95_latency_ms": 0,
        }
        
        latencies = []
        
        for entry in entries:
            provider = entry.get("provider", "unknown")
            model = entry.get("model", "unknown")
            status = entry.get("status", 0)
            latency = entry.get("latency_ms", 0)
            
            if latency:
                latencies.append(latency)
            
            # Provider stats
            if provider not in stats["by_provider"]:
                stats["by_provider"][provider] = {"count": 0, "errors": 0, "total_latency_ms": 0}
            stats["by_provider"][provider]["count"] += 1
            stats["by_provider"][provider]["total_latency_ms"] += latency
            if status >= 400:
                stats["by_provider"][provider]["errors"] += 1
            
            # Model stats
            if model not in stats["by_model"]:
                stats["by_model"][model] = {"count": 0}
            stats["by_model"][model]["count"] += 1
            
            # Status counts
            status_key = str(status) if status else "unknown"
            stats["status_counts"][status_key] = stats["status_counts"].get(status_key, 0) + 1
        
        # Compute average latency
        if latencies:
            stats["avg_latency_ms"] = round(sum(latencies) / len(latencies), 2)
            sorted_latencies = sorted(latencies)
            p95_idx = int(len(sorted_latencies) * 0.95)
            stats["p95_latency_ms"] = round(sorted_latencies[min(p95_idx, len(sorted_latencies)-1)], 2)
        
        # Compute error rates
        for provider in stats["by_provider"]:
            count = stats["by_provider"][provider]["count"]
            errors = stats["by_provider"][provider]["errors"]
            stats["by_provider"][provider]["error_rate"] = round(errors / count * 100, 2) if count else 0
            stats["by_provider"][provider]["avg_latency_ms"] = round(
                stats["by_provider"][provider]["total_latency_ms"] / count, 2
            ) if count else 0
        
        return stats


# Global logger instance (created lazily)
_global_logger: Optional[RequestLogger] = None


def get_request_logger() -> Optional[RequestLogger]:
    """Get or create the global request logger instance.
    
    Uses REQUEST_LOG env var to determine log path.
    """
    global _global_logger
    
    if _global_logger is not None:
        return _global_logger
    
    log_path = os.environ.get("REQUEST_LOG", "")
    if not log_path:
        return None
    
    _global_logger = RequestLogger(log_path)
    return _global_logger


def init_request_logger() -> None:
    """Initialize request logger from environment.

    Call this during startup if REQUEST_LOG is set.
    """
    log_path = os.environ.get("REQUEST_LOG", "")
    if log_path:
        get_request_logger()


# ---------------------------------------------------------------------------
# ASGI middleware
# ---------------------------------------------------------------------------

def _scope_client_ip(scope: Dict[str, Any]) -> Optional[str]:
    """Client IP for a raw ASGI scope.

    Honours X-Forwarded-For / X-Real-IP so requests arriving through a
    reverse proxy are attributed to the original client, mirroring
    routes._extract_client_ip on the Request object.
    """
    for key, value in scope.get("headers") or []:
        if not isinstance(key, (bytes, bytearray)) or not isinstance(value, (bytes, bytearray)):
            continue
        name = bytes(key).lower()
        if name not in (b"x-forwarded-for", b"x-real-ip"):
            continue
        text = bytes(value).decode("latin-1").strip()
        if not text:
            continue
        first = text.split(",")[0].strip()
        # Strip a trailing :port only on the IPv4 form ("1.2.3.4:5678");
        # splitting an IPv6 literal like "::1" would mangle it.
        if first.count(":") == 1 and "." in first:
            first = first.split(":", 1)[0]
        return first or None
    client = scope.get("client")
    if client and client[0]:
        return str(client[0])
    return None


class RequestLoggingMiddleware:
    """Pure-ASGI middleware: one analytics line per HTTP request.

    Sits in front of the whole app so every response is logged exactly once,
    including the paths a handler-level call site would miss:

    - early-return errors (400 invalid json, 429 rate limited, 503 no keys)
    - requests for unknown routes (404)
    - handler exceptions (no response ever started)

    Handlers publish what only they know — provider, model, harness,
    namespace, request id — on ``request.state`` (the same underlying dict
    as ``scope["state"]``); this middleware reads it after the response
    completes.

    Latency spans the full request/response cycle; for SSE streams that is
    time-to-final-chunk, not time-to-first-byte. ``bytes`` sums the response
    body chunk sizes ASGI reports.

    Never raises: a logging failure must not affect request handling.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            # WebSocket / lifespan scopes have no request/response pair to log.
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        seen: Dict[str, Any] = {"status": None, "bytes": 0, "error": None}
        # Pre-create the state dict: Starlette's HTTPConnection.state wraps
        # this exact dict, so handler assignments to request.state land here.
        state: Dict[str, Any] = scope.setdefault("state", {})

        async def send_wrapper(message: Dict[str, Any]) -> None:
            mtype = message.get("type")
            if mtype == "http.response.start":
                seen["status"] = message.get("status")
            elif mtype == "http.response.body":
                seen["bytes"] += len(message.get("body") or b"")
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as e:  # noqa: BLE001 - recorded, then re-raised
            seen["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            try:
                self._record(scope, state, seen, (time.perf_counter() - started) * 1000.0)
            except Exception:  # noqa: BLE001 - logging must never break a request
                pass

    def _record(
        self,
        scope: Dict[str, Any],
        state: Dict[str, Any],
        seen: Dict[str, Any],
        latency_ms: float,
    ) -> None:
        logger = get_request_logger()
        if logger is None:
            return

        entry: Dict[str, Any] = {
            "provider": state.get("atlas_provider") or "unknown",
            "client_ip": _scope_client_ip(scope) or "",
            "latency_ms": round(latency_ms, 2),
            # A handler that died before responding anything counts as status 0.
            "status": seen["status"] if seen["status"] is not None else 0,
            "bytes": seen["bytes"],
            "endpoint": scope.get("path", ""),
            "method": scope.get("method", ""),
        }

        model = state.get("atlas_model")
        if model:
            entry["model"] = model
        harness = state.get("atlas_harness")
        if harness:
            entry["harness"] = harness
        namespace = state.get("atlas_namespace")
        if namespace:
            entry["namespace"] = namespace
        rid = state.get("atlas_request_id")
        if rid:
            entry["request_id"] = rid
        if seen["error"]:
            entry["error"] = seen["error"][:500]

        logger.log_request(entry)


def shutdown_request_logger() -> None:
    """Shutdown the global request logger.
    
    Call this during shutdown to flush and close the log file.
    """
    global _global_logger
    if _global_logger:
        _global_logger.close()
        _global_logger = None