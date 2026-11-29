"""Tests for IP-based rate limiting.

Run with: python -m pytest tests/test_rate_limiter.py -v
"""

import pytest
import time

# Import locally to avoid path issues in pytest
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proxy.rate_limit import IPRateLimiter, create_rate_limiter


class TestIPRateLimiter:
    """Test suite for IP rate limiting functionality."""
    
    def test_window_key_format(self):
        """Test that window keys are formatted correctly."""
        limiter = IPRateLimiter(window_seconds=60, max_requests=100)
        key = limiter._window_key("192.168.1.1", 120)
        assert "192.168.1.1" in key
        assert "2" in key
    
    def test_allows_within_limit(self):
        """Test that requests under the limit are allowed."""
        limiter = IPRateLimiter(window_seconds=60, max_requests=10)
        for _ in range(10):
            assert limiter.allow_request("192.168.1.1") is True
    
    def test_blocks_over_limit(self):
        """Test that requests over the limit are blocked."""
        limiter = IPRateLimiter(window_seconds=60, max_requests=3)
        # First 3 should be allowed
        assert limiter.allow_request("192.168.1.1") is True
        assert limiter.allow_request("192.168.1.1") is True
        assert limiter.allow_request("192.168.1.1") is True
        # 4th should be blocked
        assert limiter.allow_request("192.168.1.1") is False
    
    def test_different_ips_tracked_separately(self):
        """Test that different IPs are tracked independently."""
        limiter = IPRateLimiter(window_seconds=60, max_requests=2)
        # IP 1 hits limit
        assert limiter.allow_request("192.168.1.1") is True
        assert limiter.allow_request("192.168.1.1") is True
        assert limiter.allow_request("192.168.1.1") is False
        # IP 2 should still be allowed
        assert limiter.allow_request("192.168.1.2") is True
    
    def test_allows_requests_without_ip(self):
        """Test that requests without identifiable IP are allowed."""
        limiter = IPRateLimiter(window_seconds=60, max_requests=1)
        assert limiter.allow_request(None) is True
        assert limiter.allow_request("") is True
        assert limiter.allow_request("   ") is True
    
    def test_window_sliding(self):
        """Test that old requests are eventually forgotten."""
        limiter = IPRateLimiter(window_seconds=1, max_requests=2)
        # Use up the quota
        assert limiter.allow_request("192.168.1.1") is True
        assert limiter.allow_request("192.168.1.1") is True
        assert limiter.allow_request("192.168.1.1") is False
        # Wait for window to expire
        time.sleep(1.1)
        # Should be allowed again
        assert limiter.allow_request("192.168.1.1") is True
    
    def test_remaining_requests(self):
        """Test remaining requests calculation."""
        limiter = IPRateLimiter(window_seconds=60, max_requests=10)
        assert limiter.remaining_requests("192.168.1.1") == 10
        limiter.allow_request("192.168.1.1")
        assert limiter.remaining_requests("192.168.1.1") == 9
    
    def test_remaining_requests_for_unknown_ip(self):
        """Test remaining requests for unknown IP returns max."""
        limiter = IPRateLimiter(window_seconds=60, max_requests=10)
        assert limiter.remaining_requests("192.168.1.999") == 10
    
    def test_create_rate_limiter_defaults(self):
        """Test factory function uses defaults when env not set."""
        limiter = create_rate_limiter()
        assert limiter.window_seconds == 60
        assert limiter.max_requests == 100
