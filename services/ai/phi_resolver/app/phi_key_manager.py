"""
Get-or-create per-tenant PHI keys (ADR-011). Copied verbatim from the orchestrator's
app/core/phi_key_manager.py, only the model import path changed (this service keeps its models in
one app/models.py rather than a package). Sits between phi_crypto.py (pure crypto, no I/O) and
`phi_tenant_keys` (storage): unwraps the stored DEK/HMAC key pair for a tenant that already has
one — the only path this service ever exercises, since it never mints new tenant keys (only the
orchestrator's tokenize flow does that, via its own copy of this same function). Callers get back
raw key material and are responsible for zeroing it (`phi_crypto._zero_bytes` via the returned
`TenantPhiKeys.zero()`) once done — mirroring `CredentialCrypto`'s own "caller zeroes after use"
discipline.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import PhiTenantKey
from app.phi_crypto import PhiCrypto, get_phi_crypto


@dataclass
class TenantPhiKeys:
    dek: bytearray
    hmac_key: bytearray
    key_version: int

    def zero(self) -> None:
        for buf in (self.dek, self.hmac_key):
            n = len(buf)
            if n:
                buf[:] = b"\x00" * n


async def get_or_create_tenant_keys(
    session: AsyncSession, tenant_id: uuid.UUID, *, crypto: PhiCrypto | None = None
) -> TenantPhiKeys:
    """Not safe against a concurrent first-use race between two requests for the same
    never-before-seen tenant — both could generate and attempt to insert a row. Handled with
    `ON CONFLICT DO NOTHING` followed by a re-read: the loser's generated key material is simply
    discarded in favor of whichever row actually landed, so both callers converge on the same
    stored key regardless of which one "won." In this service specifically, the "create" branch
    should never actually run in practice — every tenant this service is ever asked about already
    has a key, minted by the orchestrator's own tokenize path, since resolving a token that was
    never written makes no sense. Kept identical to the orchestrator's copy anyway (not trimmed to
    a read-only variant) per the "reuse as-is" decision — a defensive no-op here, not a live path.
    """
    crypto = crypto or get_phi_crypto()

    row = (
        await session.execute(select(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
    ).scalar_one_or_none()

    if row is None:
        dek = crypto.generate_key()
        hmac_key = crypto.generate_key()
        wrapped_dek = crypto.wrap_dek(dek, str(tenant_id))
        wrapped_hmac = crypto.wrap_hmac_key(hmac_key, str(tenant_id))

        stmt = (
            pg_insert(PhiTenantKey)
            .values(
                tenant_id=tenant_id,
                wrapped_dek=wrapped_dek,
                hmac_lookup_key_wrapped=wrapped_hmac,
                key_version=1,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )
        await session.execute(stmt)
        await session.commit()

        row = (
            await session.execute(select(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
        ).scalar_one()

    dek = crypto.unwrap_dek(row.wrapped_dek, str(tenant_id))
    hmac_key = crypto.unwrap_hmac_key(row.hmac_lookup_key_wrapped, str(tenant_id))
    return TenantPhiKeys(dek=dek, hmac_key=hmac_key, key_version=row.key_version)
