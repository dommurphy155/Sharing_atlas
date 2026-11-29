"""Request logging for analytics and debugging."""

import json
import os
import time
from pathlib import Path
from typing import Dict, Any, Optional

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
        """Lazily open file in append mode."""
        if self._file is None and self.log_path:
            self._file = open(self.log_path, "a", encoding="utf-8")
    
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
    
    def get_stats(self, limit: int = 100) -> Dict[str, Any]:
        """Get aggregated statistics from the log.
        
        Returns:
            Dict with counts, latencies, and error rates by provider/model.
        """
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


def shutdown_request_logger() -> None:
    """Shutdown the global request logger.
    
    Call this during shutdown to flush and close the log file.
    """
    global _global_logger
    if _global_logger:
        _global_logger.close()
        _global_logger = None