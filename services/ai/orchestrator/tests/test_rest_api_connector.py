"""
Real end-to-end exercise of RestApiConnector against an actual local HTTP server — not mocked
transport — to prove it genuinely resolves per-tenant config, calls the network, and parses the
response. Only the LLM planning/summarizing calls are faked (no LLM provider is configured in
this dev environment), matching the same "deferred import, fails clean" contract
graph/nodes/planner.py already relies on.
"""

import asyncio
import json
import threading

import pytest
import uvicorn
from fastapi import FastAPI

from app.tools.connectors.base import ConnectorContext
from app.tools.connectors.credential_resolver import ResolvedConnection
from app.tools.connectors.rest_api import RestApiConnector, _endpoints_from_openapi


@pytest.fixture(scope="module")
def fake_api_server():
    app = FastAPI()

    @app.get("/orders")
    async def list_orders(status: str | None = None):
        orders = [
            {"id": 1, "status": "shipped", "total": 42.5},
            {"id": 2, "status": "pending", "total": 10.0},
        ]
        if status:
            orders = [o for o in orders if o["status"] == status]
        return orders

    @app.get("/openapi-lite.json")
    async def spec():
        return {
            "paths": {
                "/orders": {
                    "get": {
                        "operationId": "list_orders",
                        "summary": "List orders, optionally filtered by status",
                        "parameters": [{"name": "status"}],
                    }
                }
            }
        }

    config = uvicorn.Config(app, host="127.0.0.1", port=8971, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("fake API server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8971"
    server.should_exit = True
    thread.join(timeout=5)


class _FakeCredentialResolver:
    def __init__(self, config: dict, secret: str | None = None) -> None:
        self._resolved = ResolvedConnection(secret=secret, config=config)
        self.last_connection_id: str | None = None

    async def resolve(self, tenant_id: str, *, connection_id: str | None = None) -> ResolvedConnection:
        self.last_connection_id = connection_id
        return self._resolved


class _FakeRouter:
    def __init__(self, plan: dict, answer: str) -> None:
        self._plan = plan
        self._answer = answer

    async def chat(self, messages, task, temperature=0.0):
        return json.dumps(self._plan)

    async def generate(self, prompt, task, temperature=0.0):
        return self._answer


def test_fetch_schema_forwards_the_callers_connection_id_to_the_resolver(fake_api_server):
    """Multi-Connection Querying foundation: a real regression this test would have caught
    immediately — `ctx.connection_id` used to be silently dropped by every connector."""
    resolver = _FakeCredentialResolver(config={"base_url": fake_api_server, "endpoints": []})
    connector = RestApiConnector(credential_resolver=resolver)

    asyncio.run(connector.fetch_schema(ConnectorContext(tenant_id="t1", connection_id="conn-42")))
    assert resolver.last_connection_id == "conn-42"


def test_fetch_schema_from_explicit_endpoints(fake_api_server):
    connector = RestApiConnector(
        credential_resolver=_FakeCredentialResolver(
            config={
                "base_url": fake_api_server,
                "endpoints": [
                    {"name": "list_orders", "method": "GET", "path": "/orders", "description": "list orders", "params": ["status"]}
                ],
            }
        )
    )
    ctx = ConnectorContext(tenant_id="t1")
    schema = asyncio.run(connector.fetch_schema(ctx))
    assert schema.connector_type == "rest_api"
    assert schema.entities[0].name == "list_orders"
    assert schema.entities[0].fields[0]["name"] == "status"


def test_fetch_schema_from_openapi_spec(fake_api_server):
    connector = RestApiConnector(
        credential_resolver=_FakeCredentialResolver(
            config={"base_url": fake_api_server, "openapi_spec_url": f"{fake_api_server}/openapi-lite.json"}
        )
    )
    ctx = ConnectorContext(tenant_id="t1")
    schema = asyncio.run(connector.fetch_schema(ctx))
    assert any(e.name == "list_orders" for e in schema.entities)


def test_endpoints_from_openapi_helper_parses_paths_and_methods():
    spec = {
        "paths": {
            "/widgets": {"get": {"operationId": "list_widgets", "parameters": [{"name": "q"}]}},
            "/widgets/{id}": {"delete": {"summary": "Remove a widget"}},
        }
    }
    endpoints = _endpoints_from_openapi(spec)
    names = {e["name"] for e in endpoints}
    assert "list_widgets" in names
    assert any(e["method"] == "DELETE" and e["path"] == "/widgets/{id}" for e in endpoints)


def test_query_calls_real_endpoint_and_returns_parsed_data(fake_api_server, monkeypatch):
    connector = RestApiConnector(
        credential_resolver=_FakeCredentialResolver(
            config={
                "base_url": fake_api_server,
                "endpoints": [
                    {"name": "list_orders", "method": "GET", "path": "/orders", "params": ["status"]}
                ],
            },
            secret="fake-token",
        )
    )
    fake_router = _FakeRouter(
        plan={"endpoint": "list_orders", "params": {"status": "shipped"}},
        answer="There is 1 shipped order totalling $42.50.",
    )
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("How many orders shipped?", ctx))

    assert result.success is True
    assert result.row_count == 1
    assert result.data == [{"id": 1, "status": "shipped", "total": 42.5}]
    assert result.answer == "There is 1 shipped order totalling $42.50."
    assert result.query_used == f"GET {fake_api_server}/orders"


def test_query_degrades_cleanly_when_no_endpoints_configured(fake_api_server):
    connector = RestApiConnector(
        credential_resolver=_FakeCredentialResolver(config={"base_url": fake_api_server})
    )
    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("anything", ctx))
    assert result.success is False
    assert "no registered endpoints" in result.error


def test_query_degrades_cleanly_when_llm_unavailable(fake_api_server):
    # No monkeypatch of get_model_router -> the real one runs, and with no LLM providers
    # configured in this dev environment it raises, which must surface as a clean failure.
    connector = RestApiConnector(
        credential_resolver=_FakeCredentialResolver(
            config={
                "base_url": fake_api_server,
                "endpoints": [{"name": "list_orders", "method": "GET", "path": "/orders", "params": []}],
            }
        )
    )
    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("How many orders?", ctx))
    assert result.success is False
    assert result.error
