import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection import Connection


class ConnectionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        tenant_id: uuid.UUID,
        connector_type: str,
        display_name: str,
        config: dict | None = None,
        secret_encrypted: str | None = None,
        is_default: bool = False,
    ) -> Connection:
        connection = Connection(
            tenant_id=tenant_id,
            connector_type=connector_type,
            display_name=display_name,
            config=config or {},
            secret_encrypted=secret_encrypted,
            is_default=is_default,
        )
        self.session.add(connection)
        await self.session.flush()
        return connection

    async def get(self, connection_id: uuid.UUID) -> Connection | None:
        return await self.session.get(Connection, connection_id)

    async def get_default(self, tenant_id: uuid.UUID, connector_type: str) -> Connection | None:
        """The connector's resolution rule: explicit `is_default` wins, else fall back to
        whichever connection of this type the tenant registered first — a tenant with exactly
        one connection of a given type never has to remember to flag it."""
        stmt = (
            select(Connection)
            .where(Connection.tenant_id == tenant_id, Connection.connector_type == connector_type)
            .order_by(Connection.is_default.desc(), Connection.created_at.asc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def list_for_tenant(self, tenant_id: uuid.UUID) -> list[Connection]:
        stmt = select(Connection).where(Connection.tenant_id == tenant_id).order_by(Connection.created_at)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
