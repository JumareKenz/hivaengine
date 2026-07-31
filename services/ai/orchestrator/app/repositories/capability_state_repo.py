from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.capability_state import CapabilityState


class CapabilityStateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, name: str, version: str) -> CapabilityState | None:
        stmt = select(CapabilityState).where(
            CapabilityState.capability_name == name, CapabilityState.capability_version == version
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def disabled_versions(self, name: str) -> set[str]:
        """One indexed query (`ix_capability_states_capability_name`) for every explicitly-disabled
        version of `name`, rather than one query per version. "No record = enabled" means only
        rows that exist AND are disabled matter here — an enabled row and no row are the same
        thing to every caller of this method."""
        stmt = select(CapabilityState.capability_version).where(
            CapabilityState.capability_name == name, CapabilityState.enabled.is_(False)
        )
        result = await self.session.execute(stmt)
        return set(result.scalars().all())

    async def set_enabled(
        self, name: str, version: str, enabled: bool, *, actor_id: str, reason: str | None = None
    ) -> CapabilityState:
        """Upsert by `(name, version)` — the unique constraint means at most one row per
        capability version ever exists, so "set the state" is always either an insert or an
        update, never a choice a caller has to make."""
        existing = await self.get(name, version)
        if existing is not None:
            existing.enabled = enabled
            existing.updated_by = actor_id
            existing.reason = reason
            existing.updated_at = datetime.now(timezone.utc)
            await self.session.flush()
            return existing

        state = CapabilityState(
            capability_name=name,
            capability_version=version,
            enabled=enabled,
            updated_by=actor_id,
            reason=reason,
        )
        self.session.add(state)
        await self.session.flush()
        return state
