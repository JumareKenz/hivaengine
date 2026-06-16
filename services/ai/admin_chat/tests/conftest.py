"""
Root conftest for admin_chat test suite.
Provides shared markers, fixtures, and utilities.
"""

import asyncio
import hashlib
import pytest

# ── Pytest markers ────────────────────────────────────────────────────────────

def pytest_configure(config):
    config.addinivalue_line("markers", "unit: Fast unit tests, no I/O")
    config.addinivalue_line("markers", "integration: Integration tests with test DB")
    config.addinivalue_line("markers", "live_llm: Accuracy tests requiring real Groq API calls")
    config.addinivalue_line("markers", "stress: Performance and concurrency tests")


# ── Global fixtures ───────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_circuit_breakers():
    """Reset all circuit breakers to CLOSED before every test."""
    from app.core.circuit_breaker import CircuitBreaker

    # Collect all known breaker instances and reset them
    # OpenRouterClient creates one at module level
    from app.services.groq_client import groq_client
    if hasattr(groq_client, "circuit"):
        groq_client.circuit.reset()

    # Also reset any breakers that might exist in state_sql_engine
    try:
        from app.core.nl_to_sql import state_sql_engine
        if hasattr(state_sql_engine, "circuit"):
            state_sql_engine.circuit.reset()
    except Exception:
        pass

    yield


@pytest.fixture
def reset_fakeredis():
    """Provide a fresh fakeredis instance for each test."""
    try:
        from fakeredis import FakeAsyncRedis
    except ImportError:
        pytest.skip("fakeredis not installed")

    fake = FakeAsyncRedis()
    yield fake
    # Best-effort cleanup
    try:
        asyncio.get_event_loop().run_until_complete(fake.flushall())
    except Exception:
        pass


@pytest.fixture
def schema_snapshot():
    """Minimal schema snapshot for AST/prompt tests."""
    return {
        "database": "test_db",
        "db_type": "sqlite",
        "tables": [
            {
                "name": "users",
                "estimated_rows": 100,
                "columns": [
                    {"name": "id", "type": "INTEGER", "nullable": False, "key": "PRI"},
                    {"name": "name", "type": "TEXT", "nullable": False},
                    {"name": "email", "type": "TEXT", "nullable": True},
                    {"name": "created_at", "type": "TEXT", "nullable": True},
                    {"name": "status", "type": "TEXT", "nullable": True},
                    {"name": "tier", "type": "TEXT", "nullable": True},
                ],
            },
            {
                "name": "orders",
                "estimated_rows": 500,
                "columns": [
                    {"name": "id", "type": "INTEGER", "nullable": False, "key": "PRI"},
                    {"name": "user_id", "type": "INTEGER", "nullable": False},
                    {"name": "total", "type": "REAL", "nullable": False},
                    {"name": "status", "type": "TEXT", "nullable": True},
                    {"name": "created_at", "type": "TEXT", "nullable": True},
                ],
            },
            {
                "name": "products",
                "estimated_rows": 50,
                "columns": [
                    {"name": "id", "type": "INTEGER", "nullable": False, "key": "PRI"},
                    {"name": "name", "type": "TEXT", "nullable": False},
                    {"name": "price", "type": "REAL", "nullable": False},
                    {"name": "category", "type": "TEXT", "nullable": True},
                    {"name": "stock", "type": "INTEGER", "nullable": True},
                ],
            },
        ],
    }


def _make_platform_client(override_auth=True):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.v2.routes import router as v2_router, PlatformUser
    from app.api.dependencies import authenticate
    from app.api.v2.routes import require_platform_api_key
    from app.core.state_config import state_config_manager

    # Ensure state config is loaded before routes are registered
    if not state_config_manager._initialized:
        state_config_manager.initialize()

    app = FastAPI()
    app.include_router(v2_router, prefix="/api/v2")

    if override_auth:
        def _mock_auth():
            return {
                "user_id": "admin",
                "auth_method": "api_key",
                "authenticated": True,
                "org_id": "test-org-001",
                "org_name": "Test Org",
                "org_role": "org_admin",
            }

        async def _mock_platform_api_key():
            return PlatformUser(
                org_id="test-org-001",
                org_role="org_admin",
                user_id="admin",
            )

        app.dependency_overrides[authenticate] = _mock_auth
        app.dependency_overrides[require_platform_api_key] = _mock_platform_api_key

    client = TestClient(app)
    return client


@pytest.fixture
def platform_client():
    """Sync HTTP test client with auth dependencies overridden."""
    client = _make_platform_client(override_auth=True)
    yield client
    client.close()


@pytest.fixture
def platform_client_raw_auth():
    """Sync HTTP test client WITHOUT auth overrides (for testing auth itself)."""
    client = _make_platform_client(override_auth=False)
    yield client
    client.close()
