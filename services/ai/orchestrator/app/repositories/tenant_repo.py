from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tenant import Tenant


class TenantRepository:
    """The identity bridge (blueprint 07-auth-multitenancy-governance.md §7.2) as actual code:
    a real JWT carries an `org_id` claim minted by chatbot_platform (confirmed via auth
    research), never an orchestrator-native tenant_id — every authenticated request resolves
    that external id to our internal UUID, creating the bridge row on first sight rather than
    requiring a separate backfill step before the orchestrator can be used at all."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_chatbot_platform_org_id(self, org_id: str) -> Tenant | None:
        """Read-only counterpart to get_or_create, for paths that must not bring a tenant into
        existence as a side effect — resolving a tenant's stored credentials, for instance, where
        creating a bridge row would turn "this tenant has nothing configured" into a write."""
        result = await self.session.execute(select(Tenant).where(Tenant.chatbot_platform_org_id == org_id))
        return result.scalar_one_or_none()

    async def get_or_create_by_chatbot_platform_org_id(
        self, org_id: str, display_name: str | None = None
    ) -> Tenant:
        stmt = select(Tenant).where(Tenant.chatbot_platform_org_id == org_id)
        result = await self.session.execute(stmt)
        tenant = result.scalar_one_or_none()
        if tenant is not None:
            return tenant

        tenant = Tenant(
            display_name=display_name or org_id,
            chatbot_platform_org_id=org_id,
        )
        try:
            # SAVEPOINT, not a full rollback — the caller's session may already hold other
            # pending writes (e.g. a conversation created in the same request) that a bare
            # session.rollback() would silently discard on a benign unique-constraint race.
            async with self.session.begin_nested():
                self.session.add(tenant)
                await self.session.flush()
        except IntegrityError:
            result = await self.session.execute(stmt)
            tenant = result.scalar_one()
        return tenant
