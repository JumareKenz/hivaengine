"""
DHIS2 is HIVA's current health-sector deployment target, but it is exactly one connector
implementation — the core graph, the Data Agent, and the Tool Registry never import this module
directly by name; they discover it through the same Connector protocol universal_sql.py
implements. This is the concrete fix for blueprint weakness 5 ("DHIS2 hardcoded, not connector-
abstracted"): DHIS2's org-unit/period/analytics-dimension vocabulary is now confined to this one
file instead of spread across admin_chat's application code.

Auth note: admin_chat's DHIS2 nlq routes are gated by `require_org_member` — a signed-in user's
JWT, not a service credential — so this connector forwards the acting user's own bearer token
(ConnectorContext.user_bearer_token) rather than using INTERNAL_BRIDGE_SECRET or a platform API
key. If no user token is present (e.g. a workflow-triggered call with no human in the loop),
this connector cannot act — that's a real constraint of the underlying route today, not a bug
here; the honest fix is a service-scoped DHIS2 endpoint on admin_chat, not silently swapping in
a different secret this route was never designed to accept.
"""

from typing import ClassVar

from app.tools.connectors.base import (
    Connector,
    ConnectorContext,
    ConnectorQueryResult,
    SchemaDescriptor,
    SchemaEntity,
)
from app.tools.internal.admin_chat_client import get_admin_chat_client


class Dhis2Connector:
    connector_type: ClassVar[str] = "dhis2"

    def __init__(self) -> None:
        self._client = get_admin_chat_client()

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        # DHIS2 metadata (org units, data elements/indicators) is already cached by admin_chat
        # (dhis2_metadata_cache.py) but not exposed at the platform-API layer for the
        # orchestrator to read directly today. Documented as entities the connector *understands
        # semantically*, even though live enumeration isn't wired yet in Phase A.
        return SchemaDescriptor(
            connector_type=self.connector_type,
            entities=[
                SchemaEntity(name="organisationUnit", description="Facility / district / LGA / state hierarchy"),
                SchemaEntity(name="dataElement", description="Reportable health indicator"),
                SchemaEntity(name="period", description="ISO period or relative period (e.g. LAST_QUARTER)"),
            ],
            raw={},
        )

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        if not ctx.user_bearer_token:
            return ConnectorQueryResult(
                success=False,
                source="admin_chat.dhis2_nlq",
                error=(
                    "DHIS2 connector requires an acting user's bearer token (route is "
                    "org-member-gated) — none was provided in this ConnectorContext."
                ),
            )
        if not ctx.connection_id:
            return ConnectorQueryResult(
                success=False,
                source="admin_chat.dhis2_nlq",
                error="DHIS2 connector requires a connection_id (the tenant's DHIS2 connection).",
            )
        result = await self._client.dhis2_resolve(
            user_bearer_token=ctx.user_bearer_token,
            query=natural_language_query,
            connection_id=ctx.connection_id,
        )
        return ConnectorQueryResult(
            success=result.success,
            answer=result.answer,
            data=result.data,
            row_count=len(result.data) if result.data else 0,
            query_used=str(result.analytics_params) if result.analytics_params else None,
            explanation=result.explanation,
            confidence=result.confidence,
            source="admin_chat.dhis2_nlq",
            error=result.error,
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        if not ctx.user_bearer_token or not ctx.connection_id:
            return False
        result = await self.query("How many facilities reported last month?", ctx)
        return result.success
