"""
The Data Agent's default connector for HivaLink — domain-agnostic by construction, because it
wraps admin_chat's UniversalNL2SQLEngine (admin_chat/app/core/universal_nl2sql.py), which the research
audit confirmed works against ANY connected mysql/postgresql/sqlite/mongodb schema: it resolves
the connection dynamically per org, builds compact DDL from the *live* schema, and its own
intent keywords are generic (users/transactions/content/analytics/reference/relations) — nothing
DHIS2- or health-specific. This is genuinely the right default, not just the path of least
resistance: a hospital claims DB, a retail inventory DB, and a school-attendance DB all go
through the exact same code path with zero changes.
"""

from typing import ClassVar

from app.tools.connectors.base import (
    Connector,
    ConnectorContext,
    ConnectorQueryResult,
    SchemaDescriptor,
    SchemaEntity,
)
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver
from app.tools.internal.admin_chat_client import get_admin_chat_client


class UniversalSqlConnector:
    connector_type: ClassVar[str] = "universal_sql"

    def __init__(self, credential_resolver: ConnectionCredentialResolver | None = None) -> None:
        self._client = get_admin_chat_client()
        self._credentials = credential_resolver or ConnectionCredentialResolver(connector_type="universal_sql")

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        # GET /api/v2/platform/schema (admin_chat) — added specifically to close this gap: the
        # structured table/column dict UniversalNL2SQLEngine already builds internally
        # (schema_discovery.py, cached in org_schema_cache) for every NL query, now exposed
        # directly instead of only ever being folded into an NL answer.
        resolved = await self._credentials.resolve(ctx.tenant_id)
        result = await self._client.platform_schema(
            api_key=resolved.secret,
            connection_id=ctx.connection_id or resolved.config.get("admin_chat_connection_id"),
        )
        if not result.success or not result.schema_snapshot:
            return SchemaDescriptor(
                connector_type=self.connector_type,
                entities=[],
                raw={"error": result.error},
            )
        tables = result.schema_snapshot.get("tables", [])
        return SchemaDescriptor(
            connector_type=self.connector_type,
            entities=[
                SchemaEntity(
                    name=table["name"],
                    description=f"~{table.get('estimated_rows', 0)} rows",
                    fields=[
                        {
                            "name": col["name"],
                            "type": col.get("type", ""),
                            "description": "primary key" if col.get("key") == "PRI" else "",
                        }
                        for col in table.get("columns", [])
                    ],
                )
                for table in tables
            ],
            raw={"db_type": result.db_type, "connection_id": result.connection_id},
        )

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        resolved = await self._credentials.resolve(ctx.tenant_id)
        result = await self._client.platform_query(
            api_key=resolved.secret,
            query=natural_language_query,
            connection_id=ctx.connection_id or resolved.config.get("admin_chat_connection_id"),
        )
        return ConnectorQueryResult(
            success=result.success,
            answer=result.answer,
            data=result.data,
            row_count=result.row_count,
            query_used=result.sql_query,
            explanation=result.explanation,
            confidence=result.confidence,
            execution_ms=result.execution_ms,
            source="admin_chat.universal_nl2sql",
            error=result.error,
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        # Same gap as fetch_schema — no dedicated test-connection route at the platform-API
        # layer (DynamicConnectionManager.test_connection exists but is internal to admin_chat).
        # Best-effort proxy: a cheap query must succeed.
        try:
            result = await self.query("SELECT 1", ctx)
            return result.success
        except Exception:
            return False
