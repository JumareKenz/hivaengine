"""
Phase 5 Performance Benchmarking Tests

Measure latency and correctness of representative RAG queries.
"""

import pytest
import requests
import time
import statistics
import uuid
from typing import List, Dict

# Service endpoints
MAIN_RAG_URL = "http://localhost:8000"
PLATFORM_URL = "http://localhost:8400"

# Benchmark configuration
WARMUP_REQUESTS = 2
BENCHMARK_REQUESTS = 5
SLOW_THRESHOLD_MS = 5000  # 5 seconds is considered slow


class TestProviderRAGPerformance:
    """Benchmark Provider RAG query performance."""

    def _measure_latency(self, url: str, payload: dict, headers: dict = None) -> tuple:
        """Measure request latency and return (latency_ms, status_code, response)."""
        start = time.time()
        response = requests.post(url, json=payload, headers=headers, timeout=60)
        latency_ms = (time.time() - start) * 1000
        return latency_ms, response.status_code, response

    def test_provider_rag_latency_baseline(self):
        """Measure baseline latency for Provider RAG queries."""
        url = f"{MAIN_RAG_URL}/api/v1/providers/ask"
        
        # Warmup
        for _ in range(WARMUP_REQUESTS):
            requests.post(url, json={"query": "warmup", "top_k": 1}, timeout=30)
        
        # Benchmark
        latencies = []
        for i in range(BENCHMARK_REQUESTS):
            session_id = str(uuid.uuid4())
            latency_ms, status_code, response = self._measure_latency(
                url,
                {"query": "What providers are available?", "session_id": session_id, "top_k": 5}
            )
            assert status_code == 200, f"Query failed with status {status_code}"
            latencies.append(latency_ms)
            time.sleep(0.5)  # Small delay between requests
        
        # Calculate statistics
        avg_latency = statistics.mean(latencies)
        median_latency = statistics.median(latencies)
        max_latency = max(latencies)
        min_latency = min(latencies)
        
        print(f"\nProvider RAG Latency ({BENCHMARK_REQUESTS} requests):")
        print(f"  Average: {avg_latency:.1f}ms")
        print(f"  Median:  {median_latency:.1f}ms")
        print(f"  Min:     {min_latency:.1f}ms")
        print(f"  Max:     {max_latency:.1f}ms")
        
        # Assertions
        assert avg_latency < SLOW_THRESHOLD_MS, f"Average latency {avg_latency:.1f}ms exceeds threshold"
        assert max_latency < SLOW_THRESHOLD_MS * 2, f"Max latency {max_latency:.1f}ms exceeds threshold"

    def test_provider_rag_response_structure(self):
        """Verify Provider RAG responses have correct structure."""
        url = f"{MAIN_RAG_URL}/api/v1/providers/ask"
        
        test_queries = [
            "What providers are in Lagos?",
            "How do I enroll a new provider?",
            "xyz_unknown_topic_123",  # Should return refusal
        ]
        
        for query in test_queries:
            response = requests.post(
                url,
                json={"query": query, "top_k": 3},
                timeout=30
            )
            assert response.status_code == 200
            
            data = response.json()
            required_fields = ["answer", "confidence", "confidence_score", "is_grounded", "is_refusal", "session_id"]
            for field in required_fields:
                assert field in data, f"Missing field: {field}"
            
            # Validate field types
            assert isinstance(data["answer"], str)
            assert isinstance(data["confidence"], str)
            assert isinstance(data["confidence_score"], (int, float))
            assert isinstance(data["is_grounded"], bool)
            assert isinstance(data["is_refusal"], bool)

    def test_provider_rag_handles_unknown_topics(self):
        """Verify Provider RAG properly refuses unknown topics."""
        url = f"{MAIN_RAG_URL}/api/v1/providers/ask"
        
        unknown_queries = [
            "xyz123unknown",
            "What is the weather today?",
            "Tell me about Mars colonization",
        ]
        
        for query in unknown_queries:
            response = requests.post(
                url,
                json={"query": query, "top_k": 3},
                timeout=30
            )
            assert response.status_code == 200
            
            data = response.json()
            # Unknown topics should result in refusal or low confidence
            assert data["is_refusal"] is True or data["confidence"] in ["none", "low"], \
                f"Expected refusal for unknown query '{query}', got confidence={data['confidence']}"


class TestMainServiceHealthPerformance:
    """Benchmark health check performance."""

    def test_health_check_latency(self):
        """Health check should be fast (< 100ms)."""
        latencies = []
        
        for _ in range(10):
            start = time.time()
            response = requests.get(f"{MAIN_RAG_URL}/health", timeout=5)
            latency_ms = (time.time() - start) * 1000
            latencies.append(latency_ms)
            assert response.status_code == 200
        
        avg_latency = statistics.mean(latencies)
        print(f"\nHealth Check Latency (10 requests): {avg_latency:.1f}ms average")
        
        assert avg_latency < 100, f"Health check too slow: {avg_latency:.1f}ms"


class TestPlatformServicePerformance:
    """Benchmark Platform service performance."""

    def test_platform_health_latency(self):
        """Platform health check should be fast."""
        latencies = []
        
        for _ in range(5):
            start = time.time()
            response = requests.get(f"{PLATFORM_URL}/api/v1/health", timeout=5)
            latency_ms = (time.time() - start) * 1000
            latencies.append(latency_ms)
            assert response.status_code == 200
        
        avg_latency = statistics.mean(latencies)
        print(f"\nPlatform Health Latency (5 requests): {avg_latency:.1f}ms average")
        
        assert avg_latency < 500, f"Platform health check too slow: {avg_latency:.1f}ms"


class TestStateRoutesPerformance:
    """Verify state routes return 404 quickly."""

    def test_state_404_response_time(self):
        """404 responses for state routes should be fast."""
        latencies = []
        
        states = ["osun", "zamfa", "kano"]
        for state in states:
            start = time.time()
            response = requests.post(
                f"{MAIN_RAG_URL}/api/v1/states/{state}/query",
                json={"query": "test"},
                timeout=5
            )
            latency_ms = (time.time() - start) * 1000
            latencies.append(latency_ms)
            assert response.status_code == 404
        
        avg_latency = statistics.mean(latencies)
        print(f"\nState 404 Response Time ({len(states)} requests): {avg_latency:.1f}ms average")
        
        assert avg_latency < 100, f"404 response too slow: {avg_latency:.1f}ms"


class TestEndToEndLatency:
    """End-to-end latency tests for complete flows."""

    def test_full_provider_query_flow(self):
        """Complete provider query flow should complete within reasonable time."""
        session_id = str(uuid.uuid4())
        
        start = time.time()
        
        # Step 1: Health check
        health_response = requests.get(f"{MAIN_RAG_URL}/health", timeout=5)
        assert health_response.status_code == 200
        
        # Step 2: Query
        query_response = requests.post(
            f"{MAIN_RAG_URL}/api/v1/providers/ask",
            json={"query": "Test query", "session_id": session_id, "top_k": 3},
            timeout=30
        )
        assert query_response.status_code == 200
        
        total_time_ms = (time.time() - start) * 1000
        print(f"\nFull Provider Query Flow: {total_time_ms:.1f}ms")
        
        assert total_time_ms < 10000, f"Full flow too slow: {total_time_ms:.1f}ms"


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
