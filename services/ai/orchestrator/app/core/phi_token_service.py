"""
Reversible pseudonymization (ADR-011's `direct_identifier` strategy). Unlike `phi_transforms.py`,
this module has real I/O: it reads/writes `phi_token_vault` and calls `phi_key_manager` for the
tenant's key material. Determinism (the same value always maps to the same token, within one
tenant+column) is the entire point — it is what lets de-identified data still be grouped/counted
without ever storing the raw value where a query result can see it.
"""

from __future__ import annotations

import base64
import os
import uuid
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phi_crypto import PhiCrypto, get_phi_crypto
from app.core.phi_key_manager import TenantPhiKeys, get_or_create_tenant_keys
from app.models.phi_token_vault import PhiTokenVault

_TOKEN_PREFIX = "phi_tok_"

# Postgres (via asyncpg) refuses more than 32767 bound parameters in one statement. A `WHERE ... IN
# (...)` needs 1 param per distinct value (plus 2 fixed: tenant_id, column_key); a bulk INSERT
# needs 5 per row (see PhiTokenVault's columns below). 5000 keeps every batched query comfortably
# under that ceiling for either shape, no per-call-site arithmetic required. Real, not
# hypothetical: a genuine ~150k-row upload with a near-unique identifying column (see
# pseudonymize_batch's docstring) hit this limit directly — first discovered as a production
# background-ingestion failure, not a test.
_MAX_PARAMS_PER_QUERY_CHUNK = 5000


def _new_token() -> str:
    return _TOKEN_PREFIX + base64.urlsafe_b64encode(os.urandom(16)).decode("ascii").rstrip("=")


def is_token(value: str) -> bool:
    """Is this value already one of this platform's pseudonyms?

    Exact rather than heuristic: `_TOKEN_PREFIX` is this module's own minting convention, and a
    genuine identifier (a name, an MRN, an employee id) does not begin with it. Treating a real
    value as a token would be the dangerous error, and this cannot make it — only the reverse,
    for a raw value deliberately crafted to look like a token, which is not a threat model that
    pseudonymizing it again would address anyway.
    """
    return value.startswith(_TOKEN_PREFIX)


def _chunked(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


async def pseudonymize(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    column_key: str,
    value: str,
    *,
    crypto: PhiCrypto | None = None,
    keys: TenantPhiKeys | None = None,
) -> str:
    """Returns a deterministic, opaque token for `value` within this tenant+column. Repeated calls
    with the same `(tenant_id, column_key, value)` return the same token (a dedup lookup by HMAC
    hash — never by plaintext) rather than minting a fresh one each time, which is what preserves
    the ability to group/count distinct underlying values post-de-identification.

    `keys`: pass an already-unwrapped `TenantPhiKeys` (from `get_or_create_tenant_keys`) when a
    caller is about to pseudonymize many values for the same tenant in one request — e.g. bulk
    dataset ingestion, one call per cell — so the tenant's DEK/HMAC key is fetched and unwrapped
    ONCE instead of once per value (each unwrap is a real Vault Transit round-trip when Vault is
    configured; per-value was the root cause of uploads with many identifying columns effectively
    never completing). The caller then owns zeroing it after the whole batch, not this function.
    Omitted (the default): unchanged single-value behavior — fetch, use, zero, every call.
    """
    if is_token(value):
        # Idempotent, matching `pseudonymize_batch` — see its comment for the live double-
        # tokenization defect this prevents. The two forms must agree: a value re-tokenized by one
        # path and preserved by the other would give the same entity two identities depending on
        # which code path happened to run, which is the exact harm being fixed.
        return value

    crypto = crypto or get_phi_crypto()
    owns_keys = keys is None
    if keys is None:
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
        if owns_keys:
            keys.zero()


async def pseudonymize_batch(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    column_key: str,
    values: Iterable[str],
    *,
    keys: TenantPhiKeys,
    crypto: PhiCrypto | None = None,
) -> dict[str, str]:
    """Batched counterpart to `pseudonymize()` — resolves tokens for every DISTINCT non-empty value
    in `values` using a small, constant number of round trips (1 read, plus 1 write + 1 read only
    if any value is genuinely new), instead of `pseudonymize()`'s 1-to-4 round trips PER value.
    This is what makes bulk ingestion of a column with many identifying cells tractable: a 150k-row
    upload used to mean up to 600k sequential round trips to the PHI vault database (measured at
    ~94ms each, cross-region — not something any amount of local caching can hide); this reduces it
    to a handful, independent of row count.

    Built for exactly one caller shape: a column's worth of cell values at upload/re-transform time,
    all for the same tenant+column. Requires an already-unwrapped `keys` (fetch once via
    `get_or_create_tenant_keys` — this function never fetches or zeroes its own, unlike
    `pseudonymize()`'s single-value form, since it's meaningless to call this for just one value).

    Returns `{raw_value: token}` for every distinct non-empty value seen — callers do
    `token_map.get(value, value)` so an empty-string cell (never looked up) passes through
    unchanged, matching `pseudonymize()`'s/`apply_column_transform()`'s existing empty-value rule.
    """
    # Idempotent: a value that is ALREADY a token maps to itself and is never re-minted.
    #
    # Real defect found live (2026-08-10, analyst field test). `PhiRedactingConnector` re-applies
    # this transform to every row a connector returns as defense in depth, but an uploaded
    # dataset's rows were already tokenized at ingestion — so each sampled query pseudonymized
    # 200 already-pseudonymous values and minted a token OF A TOKEN. Three consequences, all
    # invisible: the vault grew by ~600 junk rows per narrative query (1,347 stored tokens against
    # 1,146 real clinicians when this was caught); `data.resolve_provider_names` would decrypt a
    # double token back to a token rather than a name; and worst, the SAME clinician appeared as
    # two different identifiers depending on which answer path ran, so two findings about one
    # person could not be joined and two people could not be told apart from the identifiers alone.
    #
    # Fixed here rather than at the wrapper so every caller inherits it — including re-ingestion of
    # an already-de-identified export, which had the same latent flaw.
    # Materialized once: `values` is an Iterable, so a generator caller would find the second pass
    # empty and every raw value would sail through untokenized — caught by this module's own
    # upload test, which noticed real names still present in an ingested sample.
    non_empty = {v for v in values if v}
    already_tokenized = {v for v in non_empty if is_token(v)}
    distinct_values = non_empty - already_tokenized
    if not distinct_values:
        # An entirely already-tokenized column does no crypto and no vault I/O at all — which is
        # both the correct result and, on the sampled-query path that exposed this, the whole cost.
        return {v: v for v in already_tokenized}

    crypto = crypto or get_phi_crypto()

    # hmac_value is deterministic per (value, hmac_key) — collisions would mean two different raw
    # values sharing one dedup row, which is exactly what the underlying HMAC-SHA256 lookup hash
    # is relied on elsewhere in this module to not do.
    hash_to_value: dict[str, str] = {crypto.hmac_value(v, keys.hmac_key): v for v in distinct_values}
    all_hashes = list(hash_to_value.keys())

    # Chunked, not one `IN (...)` for every distinct value — Postgres refuses more than 32767 bound
    # parameters per statement, and a real upload's identifying column can have well over that many
    # distinct values (e.g. a near-unique id column across 150k rows). Still a small, bounded
    # number of round trips overall (ceil(distinct / 5000), not one per value).
    hash_to_token: dict[str, str] = {}
    for chunk in _chunked(all_hashes, _MAX_PARAMS_PER_QUERY_CHUNK):
        existing = (
            await session.execute(
                select(PhiTokenVault.value_lookup_hash, PhiTokenVault.token).where(
                    PhiTokenVault.tenant_id == tenant_id,
                    PhiTokenVault.column_key == column_key,
                    PhiTokenVault.value_lookup_hash.in_(chunk),
                )
            )
        ).all()
        hash_to_token.update({row.value_lookup_hash: row.token for row in existing})

    missing_hashes = list(hash_to_value.keys() - hash_to_token.keys())
    if missing_hashes:
        # Each new row binds 6 params (token, tenant_id, column_key, value_lookup_hash,
        # encrypted_value, dek_key_version) — well within headroom at this chunk size, see
        # _MAX_PARAMS_PER_QUERY_CHUNK's docstring for why one constant covers both query shapes.
        for chunk in _chunked(missing_hashes, _MAX_PARAMS_PER_QUERY_CHUNK):
            new_rows = [
                {
                    "token": _new_token(),
                    "tenant_id": tenant_id,
                    "column_key": column_key,
                    "value_lookup_hash": lookup_hash,
                    "encrypted_value": crypto.encrypt_value(hash_to_value[lookup_hash], keys.dek),
                    "dek_key_version": keys.key_version,
                }
                for lookup_hash in chunk
            ]
            stmt = pg_insert(PhiTokenVault).values(new_rows).on_conflict_do_nothing(
                index_elements=["tenant_id", "column_key", "value_lookup_hash"]
            )
            await session.execute(stmt)
        await session.commit()

        # Re-read rather than trust our own generated tokens: same concurrent-first-tokenization
        # race pseudonymize() resolves by re-reading after ON CONFLICT DO NOTHING, just once per
        # chunk of the missing set instead of once per value.
        for chunk in _chunked(missing_hashes, _MAX_PARAMS_PER_QUERY_CHUNK):
            winners = (
                await session.execute(
                    select(PhiTokenVault.value_lookup_hash, PhiTokenVault.token).where(
                        PhiTokenVault.tenant_id == tenant_id,
                        PhiTokenVault.column_key == column_key,
                        PhiTokenVault.value_lookup_hash.in_(chunk),
                    )
                )
            ).all()
            hash_to_token.update({row.value_lookup_hash: row.token for row in winners})

    token_map = {hash_to_value[h]: token for h, token in hash_to_token.items()}
    # Already-pseudonymous values map to themselves, so a caller's uniform
    # `token_map.get(value, value)` keeps the identifier it already had.
    token_map.update({v: v for v in already_tokenized})
    return token_map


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
