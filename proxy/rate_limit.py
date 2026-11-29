"""IP-based rate limiting for request throttling."""

import time
from typing import Dict, Optional
import os


class IPRateLimiter:
    """Sliding window rate limiter per client IP.
    
    Tracks requests per IP address using a sliding time window.
    Blocks requests that exceed the configured limit.
    """
    
    def __init__(self, window_seconds: int = 60, max_requests: int = 100):
        self.window_seconds = window_seconds
        self.max_requests = max_requests
        # IP -> [(timestamp, count), ...] - list of (timestamp, count) tuples
        self._ip_requests: Dict[str, list] = {}
    
    def _window_key(self, ip: str, timestamp: int) -> str:
        """Generate a composite key for the time window."""
        window_idx = timestamp // self.window_seconds
        return f"{ip}:{window_idx}"
    
    def allow_request(self, client_ip: Optional[str]) -> bool:
        """Check if request from client_ip is allowed. Returns True if allowed.
        
        Uses sliding window algorithm to count requests per IP.
        """
        if not client_ip:
            return True  # Allow requests without identifiable IP
            
        now = int(time.time())
        window_idx = now // self.window_seconds
        
        # Clean old windows (keep only last 2 for sliding window)
        if client_ip in self._ip_requests:
            self._ip_requests[client_ip] = [
                (ts, count) for ts, count in self._ip_requests[client_ip]
                if ts // self.window_seconds >= window_idx - 1
            ]
        
        # Count requests in current window
        current_count = sum(
            count for ts, count in self._ip_requests.get(client_ip, [])
            if ts // self.window_seconds == window_idx
        )
        
        if current_count >= self.max_requests:
            return False
        
        # Record this request in current window
        if client_ip not in self._ip_requests:
            self._ip_requests[client_ip] = []
        self._ip_requests[client_ip].append((now, 1))
        
        return True
    
    def remaining_requests(self, client_ip: Optional[str]) -> int:
        """Return remaining requests allowed for an IP."""
        if not client_ip:
            return self.max_requests
            
        now = int(time.time())
        window_idx = now // self.window_seconds
        
        current_count = sum(
            count for ts, count in self._ip_requests.get(client_ip, [])
            if ts // self.window_seconds == window_idx
        )
        
        return max(0, self.max_requests - current_count)


def create_rate_limiter(
    window_env: str = "RATE_LIMIT_WINDOW",
    max_env: str = "RATE_LIMIT_MAX",
    default_window: int = 60,
    default_max: int = 100
) -> IPRateLimiter:
    """Factory function to create rate limiter from environment variables."""
    window = int(os.environ.get(window_env, str(default_window)))
    max_req = int(os.environ.get(max_env, str(default_max)))
    return IPRateLimiter(window_seconds=window, max_requests=max_req)