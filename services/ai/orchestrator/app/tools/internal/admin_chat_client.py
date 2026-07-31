"""
Thin HTTP client over admin_chat's existing NL2SQL entrypoints. No SQL/DHIS2-analytics logic
lives here or anywhere in the orchestrator — this only shapes requests/responses to admin_chat's
real, already-verified contracts (admin_chat/app/api/v2/routes.py, .../app/models/universal_models.py,
admin_chat/app/api/v1/portal/nlq.py).
"""

from typing import Any

from pydantic import BaseModel

from app.core.config import settings
from app.tools.internal.http_client import new_client, platform_api_key_headers, user_bearer_headers


class UniversalQueryResponse(BaseModel):
    """Mirrors admin_chat.app.models.universal_models.UniversalQueryResponse field-for-field."""

    success: bool
    query_id: str | None = None
    sql_query: str | None = None
    data: list[dict[str, Any]] | None = None
    data_column_names: list[str] | None = None
    row_count: int = 0
    answer: str | None = None
    explanation: str | None = None
    confidence: float = 0.0
    execution_ms: int = 0
    error: str | None = None
    source: str | None = None
    intent: str | None = None


class PlatformSchemaResponse(BaseModel):
    """Mirrors admin_chat.app.models.universal_models.PlatformSchemaResponse field-for-field —
    the structured schema snapshot (org_schema_cache's JSON shape: tables/columns), not a
    natural-language description of it."""

    success: bool
    connection_id: str | None = None
    db_type: str | None = None
    schema_snapshot: dict[str, Any] | None = None
    error: str | None = None


class SendEmailResponse(BaseModel):
    """Mirrors admin_chat.app.api.v1.portal.notifications.SendEmailResponse field-for-field."""

    success: bool
    error: str | None = None


class Dhis2ResolveResponse(BaseModel):
    """Loosely typed on purpose — admin_chat's DHIS2 resolve response is a DHIS2-analytics-
    shaped payload (dx/pe/ou dimension codes); the orchestrator's DHIS2 connector is the only
    caller and normalizes it into the domain-agnostic ConnectorQueryResult, so nothing else
    needs to know this shape."""

    success: bool = True
    answer: str | None = None
    analytics_params: dict[str, Any] | None = None
    data: list[dict[str, Any]] | None = None
    explanation: str | None = None
    confidence: float = 0.0
    error: str | None = None


class AdminChatClient:
    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = base_url or settings.ADMIN_CHAT_BASE_URL

    async def platform_query(
        self,
        *,
        api_key: str,
        query: str,
        connection_id: str | None = None,
        session_id: str | None = None,
        narrate: bool = True,
        max_rows: int = 1000,
    ) -> UniversalQueryResponse:
        """Domain-agnostic path — UniversalNL2SQLEngine, works against any connected
        mysql/postgresql/sqlite/mongodb schema. This is the Data Agent's default."""
        payload = {
            "query": query,
            "connection_id": connection_id,
            "session_id": session_id,
            "narrate": narrate,
            "max_rows": max_rows,
        }
        async with new_client(self._base_url) as client:
            resp = await client.post(
                "/api/v2/platform/query",
                json=payload,
                headers=platform_api_key_headers(api_key),
            )
            resp.raise_for_status()
            return UniversalQueryResponse.model_validate(resp.json())

    async def platform_schema(
        self, *, api_key: str, connection_id: str | None = None
    ) -> PlatformSchemaResponse:
        """GET /api/v2/platform/schema — added specifically for this connector (admin_chat's
        app/api/v2/routes.py + app/core/universal_nl2sql.py's new `resolve_schema()` method,
        app/models/universal_models.py's new `PlatformSchemaResponse`), since no dedicated
        schema-introspection route existed before. Verified against a real database via a
        throwaway admin_chat instance during development — the live service on :8001 was never
        touched."""
        params = {"connection_id": connection_id} if connection_id else None
        async with new_client(self._base_url) as client:
            resp = await client.get(
                "/api/v2/platform/schema",
                params=params,
                headers=platform_api_key_headers(api_key),
            )
            resp.raise_for_status()
            return PlatformSchemaResponse.model_validate(resp.json())

    async def send_email(
        self, *, api_key: str, recipients: list[str], subject: str, body_html: str
    ) -> SendEmailResponse:
        """POST /api/v1/portal/notifications/email — a new, generic (non-DHIS2-report-shaped)
        outbound-notification route, added specifically for the Reporting connector
        (app/tools/connectors/reporting.py). Same org platform API key `universal_sql` uses
        works here too: both /api/v2/platform/query's require_platform_api_key and portal
        routes' require_org_member check X-API-Key against the same org_api_keys table
        (confirmed by reading admin_chat's agency/auth.py) — but this connector resolves its own
        `connections` row rather than reusing universal_sql's, so credential resolution stays
        uniform per connector_type.
        """
        payload = {"recipients": recipients, "subject": subject, "body_html": body_html}
        async with new_client(self._base_url) as client:
            resp = await client.post(
                "/api/v1/portal/notifications/email",
                json=payload,
                headers=platform_api_key_headers(api_key),
            )
            resp.raise_for_status()
            return SendEmailResponse.model_validate(resp.json())

    async def dhis2_resolve(
        self,
        *,
        user_bearer_token: str,
        query: str,
        connection_id: str,
        use_ai: bool = True,
    ) -> Dhis2ResolveResponse:
        """DHIS2-specific path — only the DHIS2 connector calls this. Requires the acting
        user's own JWT (route is `require_org_member`-gated, not service-to-service), so the
        orchestrator forwards the caller's bearer token rather than using an internal secret.

        NOTE: mount prefix for admin_chat's portal router was not independently re-verified
        beyond the route file's own relative paths (`/dhis2/nlq/resolve`) — confirm
        `/api/v1/portal` against the live router include before first integration run.
        """
        payload = {"query": query, "connection_id": connection_id, "use_ai": use_ai}
        async with new_client(self._base_url) as client:
            resp = await client.post(
                "/api/v1/portal/dhis2/nlq/resolve",
                json=payload,
                headers=user_bearer_headers(user_bearer_token),
            )
            resp.raise_for_status()
            return Dhis2ResolveResponse.model_validate(resp.json())


_admin_chat_client: AdminChatClient | None = None


def get_admin_chat_client() -> AdminChatClient:
    global _admin_chat_client
    if _admin_chat_client is None:
        _admin_chat_client = AdminChatClient()
    return _admin_chat_client
