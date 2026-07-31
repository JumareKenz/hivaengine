"""
UniversalSqlConnector.fetch_schema against a local fake server that mirrors admin_chat's real,
verified GET /api/v2/platform/schema contract (app/api/v2/routes.py's `platform_schema` route +
app/models/universal_models.py's `PlatformSchemaResponse`) — that route and response shape were
confirmed against a live admin_chat instance and a real Postgres database (the orchestrator's
own `hiva_orchestrator` DB) during development. This test pins the contract without depending on
a live service for CI.
"""

import asyncio
import threading

import pytest
import uvicorn
from fastapi import FastAPI

from app.tools.connectors.base import ConnectorContext
from app.tools.connectors.credential_resolver import ResolvedConnection
from app.tools.connectors.universal_sql import UniversalSqlConnector
from app.tools.internal.admin_chat_client import AdminChatClient


@pytest.fixture(scope="module")
def fake_admin_chat():
    app = FastAPI()

    @app.get("/api/v2/platform/schema")
    async def schema(connection_id: str | None = None):
        return {
            "success": True,
            "connection_id": connection_id or "conn-default",
            "db_type": "postgresql",
            "schema_snapshot": {
                "db_type": "postgresql",
                "database": "testdb",
                "total_tables": 1,
                "tables": [
                    {
                        "name": "claims",
                        "estimated_rows": 14320,
                        "columns": [
                            {"name": "id", "type": "int4", "nullable": False, "key": "PRI"},
                            {"name": "lga", "type": "varchar", "nullable": True, "key": ""},
                        ],
                    }
                ],
            },
            "error": None,
        }

    config = uvicorn.Config(app, host="127.0.0.1", port=8973, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("fake admin_chat server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8973"
    server.should_exit = True
    thread.join(timeout=5)


class _FakeCredentialResolver:
    async def resolve(self, tenant_id: str) -> ResolvedConnection:
        return ResolvedConnection(secret="fake-key", config={})


def test_fetch_schema_parses_structured_tables_and_columns(fake_admin_chat):
    connector = UniversalSqlConnector(credential_resolver=_FakeCredentialResolver())
    connector._client = AdminChatClient(base_url=fake_admin_chat)

    schema = asyncio.run(connector.fetch_schema(ConnectorContext(tenant_id="t1")))

    assert schema.connector_type == "universal_sql"
    assert len(schema.entities) == 1
    entity = schema.entities[0]
    assert entity.name == "claims"
    assert "14320" in entity.description
    assert entity.fields[0]["name"] == "id"
    assert entity.fields[0]["description"] == "primary key"
    assert entity.fields[1]["name"] == "lga"
    assert entity.fields[1]["description"] == ""
