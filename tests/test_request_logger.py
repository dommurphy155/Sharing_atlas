"""Tests for request logger integration.

Run with: python -m pytest tests/test_request_logger.py -v
"""

import pytest
import json
import os
import time
from pathlib import Path

# Import locally to avoid path issues in pytest
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from proxy.request_logger import RequestLogger, RequestInspector


class TestRequestLogger:
    """Test suite for request logging functionality."""
    
    def test_log_request_writes_valid_jsonl(self, tmp_path):
        """Test that log_request writes valid JSONL entries."""
        log_file = tmp_path / "requests.jsonl"
        logger = RequestLogger(str(log_file))
        
        logger.log_request({
            "provider": "openrouter",
            "model": "claude-opus-5",
            "client_ip": "192.168.1.1",
            "latency_ms": 150.5,
            "status": 200
        })
        
        assert log_file.exists()
        with open(log_file) as f:
            entry = json.loads(f.readline())
        
        assert entry["provider"] == "openrouter"
        assert entry["model"] == "claude-opus-5"
        assert entry["client_ip"] == "192.168.1.1"
        assert entry["latency_ms"] == 150.5
        assert "timestamp" in entry
        assert "iso_time" in entry
    
    def test_log_request_multiple_entries(self, tmp_path):
        """Test that multiple log entries are appended correctly."""
        log_file = tmp_path / "requests.jsonl"
        logger = RequestLogger(str(log_file))
        
        for i in range(3):
            logger.log_request({
                "provider": "openrouter",
                "iteration": i
            })
        
        with open(log_file) as f:
            lines = f.readlines()
        
        assert len(lines) == 3
        for i, line in enumerate(lines):
            entry = json.loads(line)
            assert entry["iteration"] == i
    
    def test_log_request_empty_path_no_crash(self):
        """Test that empty log path does not crash."""
        logger = RequestLogger("")
        # Should not raise
        logger.log_request({"provider": "test"})
    
    def test_log_request_context_manager(self, tmp_path):
        """Test that context manager properly closes file."""
        log_file = tmp_path / "requests.jsonl"
        
        with RequestLogger(str(log_file)) as logger:
            logger.log_request({"test": "entry1"})
        
        # File should be closed after context exit
        # Verify by checking we can open it
        assert log_file.exists()


class TestRequestInspector:
    """Test suite for request inspection functionality."""
    
    def test_read_entries_empty_file(self, tmp_path):
        """Test reading from non-existent file returns empty list."""
        inspector = RequestInspector(str(tmp_path / "nonexistent.jsonl"))
        assert inspector.read_entries() == []
    
    def test_read_entries_with_valid_data(self, tmp_path):
        """Test reading valid JSONL entries."""
        log_file = tmp_path / "requests.jsonl"
        
        entries = [
            {"provider": "openrouter", "status": 200},
            {"provider": "huggingface", "status": 429},
            {"provider": "nvidia", "status": 500}
        ]
        
        with open(log_file, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
        
        inspector = RequestInspector(str(log_file))
        result = inspector.read_entries()
        
        assert len(result) == 3
        assert result[0]["provider"] == "openrouter"
        assert result[1]["status"] == 429
    
    def test_read_entries_limit(self, tmp_path):
        """Test read_entries respects limit parameter."""
        log_file = tmp_path / "requests.jsonl"
        
        with open(log_file, "w") as f:
            for i in range(10):
                f.write(json.dumps({"iteration": i}) + "\n")
        
        inspector = RequestInspector(str(log_file))
        result = inspector.read_entries(limit=5)
        
        assert len(result) == 5
    
    def test_get_stats_aggregates_providers(self, tmp_path):
        """Test that get_stats correctly aggregates by provider."""
        log_file = tmp_path / "requests.jsonl"
        
        entries = [
            {"provider": "openrouter", "status": 200, "latency_ms": 100},
            {"provider": "openrouter", "status": 500, "latency_ms": 200},
            {"provider": "huggingface", "status": 200, "latency_ms": 150},
            {"provider": "huggingface", "status": 200, "latency_ms": 250},
        ]
        
        with open(log_file, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
        
        inspector = RequestInspector(str(log_file))
        stats = inspector.get_stats()
        
        assert stats["total_requests"] == 4
        assert "openrouter" in stats["by_provider"]
        assert "huggingface" in stats["by_provider"]
        assert stats["by_provider"]["openrouter"]["count"] == 2
        assert stats["by_provider"]["openrouter"]["errors"] == 1
        assert stats["by_provider"]["huggingface"]["errors"] == 0
    
    def test_get_stats_latency_metrics(self, tmp_path):
        """Test that get_stats computes latency metrics correctly."""
        log_file = tmp_path / "requests.jsonl"
        
        entries = [
            {"provider": "test", "status": 200, "latency_ms": 100},
            {"provider": "test", "status": 200, "latency_ms": 200},
            {"provider": "test", "status": 200, "latency_ms": 300},
        ]
        
        with open(log_file, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
        
        inspector = RequestInspector(str(log_file))
        stats = inspector.get_stats()
        
        assert stats["avg_latency_ms"] == 200  # (100+200+300)/3
        assert stats["p95_latency_ms"] == 300  # p95 of [100,200,300]


class TestRequestLoggerWithRateLimit:
    """Test request logger integration with rate limiting."""
    
    def test_rate_limit_headers_logged(self, tmp_path):
        """Test that rate limit info can be included in logs."""
        log_file = tmp_path / "requests.jsonl"
        logger = RequestLogger(str(log_file))
        
        logger.log_request({
            "provider": "openrouter",
            "status": 429,
            "rate_limited": True,
            "client_ip": "10.0.0.1"
        })
        
        with open(log_file) as f:
            entry = json.loads(f.readline())
        
        assert entry["rate_limited"] is True
        assert entry["client_ip"] == "10.0.0.1"