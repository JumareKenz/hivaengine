"""
Reversible pseudonymization (ADR-011's `direct_identifier`/`provider_identifier` strategy).

Copied verbatim from the orchestrator's app/core/phi_token_service.py (per the "reuse as-is"
decision) — only import paths changed for this service's flatter layout. `pseudonymize()` is
included for fidelity to that decision but is never called by this service's own endpoints
(app/main.py only ever calls `reidentify()`) — the tokenize/write path stays exclusively on the
orchestrator, which is the only process that should ever be able to mint a new vault entry. Kept
here unused rather than deleted so this file stays a genuine, diffable copy of the original.
"""

from __future__ import annotations

import base64
import os
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.phi_crypto import PhiCrypto, get_phi_crypto
from app.phi_key_manager import get_or_create_tenant_keys
from app.models import PhiTokenVault

_TOKEN_PREFIX = "phi_tok_"


def _new_token() -> str:
    return _TOKEN_PREFIX + base64.urlsafe_b64encode(os.urandom(16)).decode("ascii").rstrip("=")


async def pseudonymize(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    column_key: str,
    value: str,
    *,
    crypto: PhiCrypto | None = None,
) -> str:
    """Returns a deterministic, opaque token for `value` within this tenant+column. Repeated calls
    with the same `(tenant_id, column_key, value)` return the same token (a dedup lookup by HMAC
    hash — never by plaintext) rather than minting a fresh one each time, which is what preserves
    the ability to group/count distinct underlying values post-de-identification.
    """
    crypto = crypto or get_phi_crypto()
    keys = await get_or_create_tenant_keys(session, tenant_id, crypto=crypto)
    try:
        lookup_hash = crypto.hmac_value(value, keys.hmac_key)

        existing = (
            await session.execute(
                select(PhiTokenVault.token).where(
                    PhiTokenVault.tenant_id == tenant_id,
                    PhiTokenVault.column_key == column_key,
                    PhiTokenVault.value_lookup_hash == lookup_hash,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        token = _new_token()
        encrypted_value = crypto.encrypt_value(value, keys.dek)

        stmt = (
            pg_insert(PhiTokenVault)
            .values(
                token=token,
                tenant_id=tenant_id,
                column_key=column_key,
                value_lookup_hash=lookup_hash,
                encrypted_value=encrypted_value,
                dek_key_version=keys.key_version,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "column_key", "value_lookup_hash"])
        )
        try:
            await session.execute(stmt)
            await session.commit()
        except IntegrityError:
            # Concurrent first-tokenization race for the same value — same resolution as
            # phi_key_manager's tenant-key race: the loser discards its own insert attempt and
            # re-reads whichever row actually landed, converging on one token either way.
            await session.rollback()

        winner = (
            await session.execute(
                select(PhiTokenVault.token).where(
                    PhiTokenVault.tenant_id == tenant_id,
                    PhiTokenVault.column_key == column_key,
                    PhiTokenVault.value_lookup_hash == lookup_hash,
                )
            )
        ).scalar_one()
        return winner
    finally:
        keys.zero()


async def reidentify(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    token: str,
    *,
    crypto: PhiCrypto | None = None,
) -> str | None:
    """Reverses a token back to its original value. Returns `None` if the token doesn't exist or
    doesn't belong to this tenant — a real tenant-isolation check, not just a lookup by primary
    key, since `token` alone does not encode which tenant it belongs to."""
    crypto = crypto or get_phi_crypto()

    row = (
        await session.execute(
            select(PhiTokenVault).where(PhiTokenVault.token == token, PhiTokenVault.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if row is None:
        return None

    keys = await get_or_create_tenant_keys(session, tenant_id, crypto=crypto)
    try:
        return crypto.decrypt_value(row.encrypted_value, keys.dek)
    finally:
        keys.zero()
