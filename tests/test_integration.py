"""Integration tests for health endpoints with rate limiting.

Run with: python -m pytest tests/test_integration.py -v
"""

import pytest
import json
import os
import sys
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proxy.rate_limit import IPRateLimiter, create_rate_limiter
from proxy.request_logger import RequestLogger, RequestInspector


@pytest.fixture
def rate_limiter():
    """Create a rate limiter for testing."""
    return IPRateLimiter(window_seconds=60, max_requests=10)


@pytest.fixture
def temp_log_file(tmp_path):
    """Create a temp log file for testing."""
    return str(tmp_path / "test_requests.jsonl")


class TestHealthEndpointRateLimiting:
    """Test suite for rate limiting on health endpoints."""
    
    def test_rate_limiter_blocks_after_max(self, rate_limiter):
        """Test that rate limiter blocks requests after max is reached."""
        # Use up the quota
        for i in range(10):
            assert rate_limiter.allow_request("192.168.1.1") is True
        
        # 11th should be blocked
        assert rate_limiter.allow_request("192.168.1.1") is False
    
    def test_rate_limiter_tracks_different_ips_separately(self, rate_limiter):
        """Test that different IPs are tracked independently."""
        # IP 1 hits limit
        for _ in range(10):
            rate_limiter.allow_request("192.168.1.1")
        
        # IP 2 should still be allowed
        assert rate_limiter.allow_request("192.168.1.2") is True


class TestClientIPExtraction:
    """Test client IP extraction from requests."""
    
    def test_extract_ip_from_x_forwarded_for(self):
        """Test extraction from X-Forwarded-For header."""
        from proxy.routes import _extract_client_ip
        from fastapi import Request
        
        # Create mock request
        mock_request = MagicMock(spec=Request)
        mock_request.headers = {"x-forwarded-for": "203.0.113.1, 192.168.1.1"}
        mock_request.client = None
        
        ip = _extract_client_ip(mock_request)
        assert ip == "203.0.113.1"  # First IP should be returned
    
    def test_extract_ip_from_x_real_ip(self):
        """Test extraction from X-Real-IP header."""
        from proxy.routes import _extract_client_ip
        from fastapi import Request
        
        mock_request = MagicMock(spec=Request)
        mock_request.headers = {"x-real-ip": "198.51.100.1"}
        mock_request.client = None
        
        ip = _extract_client_ip(mock_request)
        assert ip == "198.51.100.1"
    
    def test_extract_ip_fallback_to_client(self):
        """Test fallback to request.client.host."""
        from proxy.routes import _extract_client_ip
        from fastapi import Request
        
        mock_request = MagicMock(spec=Request)
        mock_request.headers = {}
        mock_client = MagicMock()
        mock_client.host = "10.0.0.1"
        mock_request.client = mock_client
        
        ip = _extract_client_ip(mock_request)
        assert ip == "10.0.0.1"


class TestEnhancedHealthResponse:
    """Test enhanced health endpoint response structure."""
    
    def test_health_response_has_rate_limit_remaining(self, rate_limiter):
        """Test that health response includes rate_limit_remaining field."""
        # Simulate the health response structure
        client_ip = "192.168.1.100"
        remaining = rate_limiter.remaining_requests(client_ip)
        
        assert remaining == 10  # Before any requests
        
        # Make a request
        rate_limiter.allow_request(client_ip)
        remaining = rate_limiter.remaining_requests(client_ip)
        
        assert remaining == 9


class TestRequestLoggerWithRateLimit:
    """Test request logger integration with rate limiting."""
    
    def test_logger_writes_rate_limited_entry(self, temp_log_file):
        """Test that rate limited requests are logged correctly."""
        logger = RequestLogger(temp_log_file)
        
        logger.log_request({
            "provider": "openrouter",
            "status": 429,
            "rate_limited": True,
            "client_ip": "10.0.0.1"
        })
        
        inspector = RequestInspector(temp_log_file)
        entries = inspector.read_entries()
        
        assert len(entries) == 1
        assert entries[0]["rate_limited"] is True
        assert entries[0]["status"] == 429


class TestIntegration:
    """End-to-end integration tests."""
    
    def test_health_endpoint_rate_limit_flow(self):
        """Test the full rate limiting flow for the health endpoint.

        Deliberately synchronous: every call in this path
        (allow_request / remaining_requests) is a plain function, and
        pytest-asyncio is not a project dependency — an `async def` here
        would never be awaited, so the test would silently vanish from the
        suite while appearing to have been run.
        """
        # Create rate limiter with low limit for testing
        limiter = IPRateLimiter(window_seconds=60, max_requests=5)
        
        client_ip = "203.0.113.50"
        
        # Should allow first 5 requests
        for i in range(5):
            assert limiter.allow_request(client_ip) is True, f"Request {i+1} should be allowed"
        
        # 6th should be blocked
        assert limiter.allow_request(client_ip) is False, "6th request should be blocked"
        
        # Remaining should be 0
        remaining = limiter.remaining_requests(client_ip)
        assert remaining == 0, f"Remaining should be 0, got {remaining}"