"""
Blueprint 08-data-model-and-schema.md — the only way a real per-tenant `connections` row (see
app/models/connection.py) gets created. Without this route, task #26's DB-backed credential
resolution (app/tools/connectors/credential_resolver.py) would have nothing to resolve outside
the single shared ADMIN_CHAT_DEV_API_KEY dev fallback.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.crypto import get_connection_crypto
from app.core.database import get_db
from app.core.graph_state import UserContext
from app.repositories.connection_repo import ConnectionRepository
from app.repositories.tenant_repo import TenantRepository

router = APIRouter(prefix="/api/v2", tags=["connections"])


class CreateConnectionRequest(BaseModel):
    connector_type: str
    display_name: str
    config: dict = {}
    secret: str | None = None  # plaintext in transit (TLS); encrypted at rest before it's stored
    is_default: bool = True


class ConnectionOut(BaseModel):
    connection_id: str
    connector_type: str
    display_name: str
    config: dict
    is_default: bool
    has_secret: bool


def _to_out(connection) -> ConnectionOut:
    return ConnectionOut(
        connection_id=str(connection.connection_id),
        connector_type=connection.connector_type,
        display_name=connection.display_name,
        config=connection.config,
        is_default=connection.is_default,
        has_secret=connection.secret_encrypted is not None,
    )


@router.post("/connections", response_model=ConnectionOut)
async def create_connection(
    body: CreateConnectionRequest,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectionOut:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    secret_encrypted = get_connection_crypto().encrypt(body.secret) if body.secret else None
    connection = await ConnectionRepository(db).create(
        tenant_id=tenant.tenant_id,
        connector_type=body.connector_type,
        display_name=body.display_name,
        config=body.config,
        secret_encrypted=secret_encrypted,
        is_default=body.is_default,
    )
    await db.commit()
    return _to_out(connection)


@router.get("/connections", response_model=list[ConnectionOut])
async def list_connections(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ConnectionOut]:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(user.tenant_id)
    connections = await ConnectionRepository(db).list_for_tenant(tenant.tenant_id)
    return [_to_out(c) for c in connections]


@router.delete("/connections/{connection_id}", status_code=204)
async def delete_connection(
    connection_id: uuid.UUID,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(user.tenant_id)
    repo = ConnectionRepository(db)
    connection = await repo.get(connection_id)
    if connection is None or connection.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=404, detail="Connection not found")
    await db.delete(connection)
    await db.commit()
