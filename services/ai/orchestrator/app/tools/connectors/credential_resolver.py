"""
Resolves a tenant's connector credentials from the `connections` table (app/models/connection.py)
instead of Phase A's single process-wide ADMIN_CHAT_DEV_API_KEY.

Deliberately opens its own short-lived session via the module-level sessionmaker rather than
accepting one from the caller: GraphState is checkpointed (LangGraph persists it to Postgres as
msgpack via app/graph/build.py's checkpointer), so it has to stay built from plain Pydantic
models/primitives all the way down through TurnInput -> ToolContext -> ConnectorContext — a live
AsyncSession has no business being threaded through that path just for one lookup a connector
makes internally.
"""

import uuid

from pydantic import BaseModel

from app.core.config import settings
from app.core.crypto import get_connection_crypto
from app.core.database import async_session
from app.repositories.connection_repo import ConnectionRepository


class ResolvedConnection(BaseModel):
    secret: str | None = None
    config: dict = {}


class ConnectionCredentialResolver:
    def __init__(self, connector_type: str) -> None:
        self.connector_type = connector_type

    async def resolve(self, tenant_id: str) -> ResolvedConnection:
        async with async_session() as session:
            connection = await ConnectionRepository(session).get_default(
                uuid.UUID(tenant_id), self.connector_type
            )

        if connection is not None:
            secret = (
                get_connection_crypto().decrypt(connection.secret_encrypted)
                if connection.secret_encrypted
                else None
            )
            return ResolvedConnection(secret=secret, config=connection.config)

        # Dev-only fallback so a single known org can be exercised locally without first calling
        # POST /api/v2/connections — gated on ENVIRONMENT so it can never silently substitute for
        # a real tenant connection outside local dev.
        if settings.ENVIRONMENT == "development" and settings.ADMIN_CHAT_DEV_API_KEY:
            return ResolvedConnection(secret=settings.ADMIN_CHAT_DEV_API_KEY, config={})

        raise RuntimeError(
            f"No {self.connector_type!r} connection configured for tenant={tenant_id!r}. "
            "Create one via POST /api/v2/connections."
        )
