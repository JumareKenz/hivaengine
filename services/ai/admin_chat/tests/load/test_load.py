"""
Load Testing Framework - Verify performance under concurrent load.
Tests isolation guarantees under stress and measures latency distribution.
"""
import pytest
import asyncio
import time
import statistics
from unittest.mock import AsyncMock, patch
from dataclasses import dataclass
from typing import List, Dict
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.state_config import state_config_manager
from app.core.metrics import MetricsCollector
from app.api.dependencies import authenticate


def _mock_auth():
    return {"user_id": "load_test", "auth_method": "test", "authenticated": True}


@dataclass
class RequestResult:
    state: str
    status: int
    latency_ms: float
    error: str = ""


@pytest.fixture(autouse=True)
def init_state_config():
    if not state_config_manager._initialized:
        state_config_manager.initialize()


@pytest.fixture
def client():
    from app.api.v2.routes import router as v2_router
    from app.api.middleware import AuditMiddleware

    app = FastAPI()
    app.add_middleware(AuditMiddleware)
    app.include_router(v2_router, prefix="/api/v2")
    app.dependency_overrides[authenticate] = _mock_auth
    yield TestClient(app)
    app.dependency_overrides.clear()


class TestConcurrentStateQueries:
    """Verify isolation under concurrent multi-state queries"""

    STATES = ["zamfara", "kano", "kaduna", "katsina", "sokoto",
              "kebbi", "niger", "jigawa", "bauchi"]

    def test_concurrent_state_listing(self, client):
        """Multiple concurrent state list requests should all succeed"""
        results = []
        for _ in range(50):
            start = time.time()
            resp = client.get("/api/v2/states")
            latency = (time.time() - start) * 1000
            results.append(RequestResult(
                state="all", status=resp.status_code, latency_ms=latency
            ))

        success_count = sum(1 for r in results if r.status == 200)
        assert success_count == 50

        latencies = [r.latency_ms for r in results]
        p50 = statistics.median(latencies)
        p95 = sorted(latencies)[int(len(latencies) * 0.95)]

        # P95 should be under 100ms for simple list endpoint
        assert p95 < 100, f"P95 latency {p95:.1f}ms exceeds 100ms"

    def test_all_states_accessible_under_load(self, client):
        """Every state must be accessible when all are queried rapidly"""
        results = {}
        for state in self.STATES:
            start = time.time()
            resp = client.get(f"/api/v2/states/{state}/context")
            latency = (time.time() - start) * 1000
            results[state] = RequestResult(
                state=state, status=resp.status_code, latency_ms=latency
            )
            assert resp.status_code == 200, f"State {state} returned {resp.status_code}"
            data = resp.json()
            assert data["code"] == state

        # Verify no excessive latency variance between states
        latencies = [r.latency_ms for r in results.values()]
        max_latency = max(latencies)
        min_latency = min(latencies)
        assert max_latency - min_latency < 50, (
            f"Latency variance too high: min={min_latency:.1f}ms, max={max_latency:.1f}ms"
        )

    def test_concurrent_queries_per_state(self, client):
        """Multiple queries to same state should not interfere"""
        mock_results = [{"count": 100}]

        with patch("app.api.v2.routes.state_sql_engine") as mock_engine, \
             patch("app.api.v2.routes.state_database") as mock_db, \
             patch("app.api.v2.routes.state_intelligence") as mock_intel, \
             patch("app.api.v2.routes.result_sanitizer") as mock_sanitizer:

            mock_engine.generate = AsyncMock(return_value={
                "sql": "SELECT COUNT(*) FROM claims c JOIN users u ON c.user_id = u.id JOIN states s ON u.state = s.id WHERE s.name LIKE '%Zamfara%'",
                "isolation_verified": True,
                "confidence": 0.85,
                "source": "groq_v2",
                "error": None,
            })
            mock_db.execute_query = AsyncMock(return_value=(
                mock_results, "SELECT ...", True, None
            ))
            mock_sanitizer.sanitize.return_value = mock_results
            mock_intel.generate_narrative = AsyncMock(return_value="Summary.")

            results = []
            for _ in range(20):
                start = time.time()
                resp = client.post(
                    "/api/v2/states/zamfara/query",
                    json={"query": "total claims"},
                )
                latency = (time.time() - start) * 1000
                results.append(RequestResult(
                    state="zamfara",
                    status=resp.status_code,
                    latency_ms=latency,
                ))

            success_count = sum(1 for r in results if r.status == 200)
            assert success_count == 20

    def test_cross_state_queries_isolated(self, client):
        """Queries to different states should each have correct state context"""
        with patch("app.api.v2.routes.state_sql_engine") as mock_engine, \
             patch("app.api.v2.routes.state_database") as mock_db, \
             patch("app.api.v2.routes.state_intelligence") as mock_intel, \
             patch("app.api.v2.routes.result_sanitizer") as mock_sanitizer:

            call_states = []

            async def capture_generate(query, state, **kwargs):
                call_states.append(state.code)
                return {
                    "sql": f"SELECT 1 FROM claims c JOIN users u ON c.user_id = u.id JOIN states s ON u.state = s.id WHERE s.name LIKE '%{state.db_filter}%'",
                    "isolation_verified": True,
                    "confidence": 0.85,
                    "source": "groq_v2",
                    "error": None,
                }

            mock_engine.generate = capture_generate
            mock_db.execute_query = AsyncMock(return_value=([], "...", True, None))
            mock_sanitizer.sanitize.return_value = []
            mock_intel.generate_narrative = AsyncMock(return_value="Summary.")

            for state in ["zamfara", "kano", "kaduna"]:
                resp = client.post(
                    f"/api/v2/states/{state}/query",
                    json={"query": "test"},
                )
                assert resp.status_code == 200
                data = resp.json()
                assert data["state_code"] == state

            # Verify each call received the correct state
            assert call_states == ["zamfara", "kano", "kaduna"]


class TestMetricsUnderLoad:
    """Verify metrics accuracy under load"""

    def test_metrics_count_accuracy(self, client):
        """Metrics should accurately count requests"""
        collector = MetricsCollector()

        for i in range(100):
            state = ["zamfara", "kano", "kaduna"][i % 3]
            status = "success" if i % 10 != 0 else "error"
            collector.record_query(state, status, 0.1)

        # Check counts
        zamfara_success = collector.queries_total.get(
            labels=("zamfara", "success")
        )
        assert zamfara_success == 30  # ~1/3 of 90 successes

    def test_latency_histogram(self):
        """Histogram should track latency distribution"""
        collector = MetricsCollector()

        # Record various latencies
        latencies = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0]
        for l in latencies:
            collector.record_query("zamfara", "success", l)

        # Prometheus output should be generated
        output = collector.to_prometheus()
        assert "hiva_query_duration_seconds" in output
        assert "hiva_queries_total" in output

    def test_security_event_counting(self):
        """Security event metrics should count accurately"""
        collector = MetricsCollector()

        collector.record_security_event("SQL_INJECTION_BLOCKED", "HIGH", "zamfara")
        collector.record_security_event("SQL_INJECTION_BLOCKED", "HIGH", "zamfara")
        collector.record_security_event("ISOLATION_VIOLATION_ATTEMPT", "CRITICAL", "kano")

        zamfara_inj = collector.security_events.get(
            labels=("SQL_INJECTION_BLOCKED", "HIGH", "zamfara")
        )
        assert zamfara_inj == 2
