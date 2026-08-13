"""
Real Postgres exercise of app/core/phi_token_service.py (ADR-011) — proves reversible
pseudonymization is genuinely deterministic and genuinely reversible, not just structurally
present. Uses the actual hiva_orchestrator database, same convention as test_audit_chain.py.
"""

import uuid

import pytest
from sqlalchemy import delete

from app.core.database import async_session
from app.core.phi_key_manager import get_or_create_tenant_keys
from app.core.phi_token_service import pseudonymize, pseudonymize_batch, reidentify
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault


@pytest.fixture
def tenant_id():
    return uuid.uuid4()


@pytest.fixture(autouse=True)
async def _cleanup(tenant_id):
    yield
    async with async_session() as session:
        await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant_id))
        await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
        await session.commit()


async def test_pseudonymize_is_deterministic_for_same_value_and_column(tenant_id):
    async with async_session() as session:
        token1 = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello")
    async with async_session() as session:
        token2 = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello")
    assert token1 == token2


async def test_pseudonymize_gives_different_tokens_for_different_values(tenant_id):
    async with async_session() as session:
        token_a = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello")
        token_b = await pseudonymize(session, tenant_id, "connA:patients:name", "Yusuf Ibrahim")
    assert token_a != token_b


async def test_pseudonymize_gives_different_tokens_for_same_value_in_different_columns(tenant_id):
    """No cross-column collision: the same literal string in two different columns must not be
    linkable to each other via a shared token — column_key is part of the dedup key, not an
    afterthought."""
    async with async_session() as session:
        token_name = await pseudonymize(session, tenant_id, "connA:patients:name", "12345678901")
        token_nin = await pseudonymize(session, tenant_id, "connA:patients:nin", "12345678901")
    assert token_name != token_nin


async def test_reidentify_reverses_pseudonymize(tenant_id):
    async with async_session() as session:
        token = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello")
    async with async_session() as session:
        value = await reidentify(session, tenant_id, token)
    assert value == "Amina Bello"


async def test_reidentify_rejects_wrong_tenant(tenant_id):
    other_tenant = uuid.uuid4()
    async with async_session() as session:
        token = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello")
    async with async_session() as session:
        value = await reidentify(session, other_tenant, token)
    assert value is None
    # cleanup the other tenant's key row too, since get_or_create_tenant_keys is NOT called for
    # a rejected lookup — nothing to clean up there, this assertion just documents that.


async def test_reidentify_unknown_token_returns_none(tenant_id):
    async with async_session() as session:
        value = await reidentify(session, tenant_id, "phi_tok_doesnotexist")
    assert value is None


async def test_pseudonymize_accepts_externally_supplied_keys_and_does_not_zero_them(tenant_id):
    """The per-request caching fix: a caller processing many values for one tenant fetches
    TenantPhiKeys ONCE and passes them in, instead of pseudonymize() re-fetching (and, when Vault
    is configured, re-unwrapping via a real Vault Transit call) on every single value. Two things
    must hold: the result is identical to the uncached path (dedup still works), and pseudonymize
    must NOT zero keys it doesn't own — the caller is responsible for that, once, after its whole
    batch, not this function after every value."""
    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)
    assert bytes(keys.dek) != b"\x00" * len(keys.dek)

    async with async_session() as session:
        token1 = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello", keys=keys)
        token2 = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello", keys=keys)
        token3 = await pseudonymize(session, tenant_id, "connA:patients:name", "Yusuf Ibrahim", keys=keys)

    assert token1 == token2  # dedup still holds under the shared-keys path
    assert token1 != token3
    # Not zeroed — pseudonymize() didn't own these keys, so it must leave their lifecycle to us.
    assert bytes(keys.dek) != b"\x00" * len(keys.dek)
    assert bytes(keys.hmac_key) != b"\x00" * len(keys.hmac_key)

    keys.zero()
    assert bytes(keys.dek) == b"\x00" * len(keys.dek)


async def test_pseudonymize_with_shared_keys_matches_the_default_uncached_path(tenant_id):
    """The shared-keys path must be observably identical to letting pseudonymize() fetch its own
    keys per call — same HMAC key in both cases (it's the same tenant), so the same value produces
    the same token either way."""
    async with async_session() as session:
        token_default = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello")

    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)
    try:
        async with async_session() as session:
            token_shared = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello", keys=keys)
    finally:
        keys.zero()

    assert token_default == token_shared


async def test_pseudonymize_batch_matches_single_value_pseudonymize(tenant_id):
    """The batched path must be observably identical to the single-value path — same tokens for
    the same values, not an approximation that happens to look right in aggregate."""
    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)
    try:
        async with async_session() as session:
            expected_a = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello", keys=keys)
            expected_b = await pseudonymize(session, tenant_id, "connA:patients:name", "Yusuf Ibrahim", keys=keys)

        async with async_session() as session:
            batch = await pseudonymize_batch(
                session, tenant_id, "connA:patients:name", ["Amina Bello", "Yusuf Ibrahim"], keys=keys
            )
    finally:
        keys.zero()

    assert batch["Amina Bello"] == expected_a
    assert batch["Yusuf Ibrahim"] == expected_b


async def test_pseudonymize_batch_dedups_repeated_values_and_skips_empty_strings(tenant_id):
    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)
    try:
        # 6 raw cells, only 2 distinct non-empty values — mirrors a real column's shape (many rows,
        # few distinct identities) and empty cells (missing data), which must never be looked up.
        values = ["Amina Bello", "Yusuf Ibrahim", "Amina Bello", "", "Yusuf Ibrahim", "Amina Bello"]
        async with async_session() as session:
            batch = await pseudonymize_batch(session, tenant_id, "connA:patients:name", values, keys=keys)
    finally:
        keys.zero()

    assert set(batch.keys()) == {"Amina Bello", "Yusuf Ibrahim"}  # "" never entered the map
    assert batch["Amina Bello"] != batch["Yusuf Ibrahim"]

    # Caller-side lookup pattern (token_map.get(value, value)) — an empty cell passes through.
    assert batch.get("", "") == ""


async def test_pseudonymize_batch_isolates_by_column_key(tenant_id):
    """Same raw value, two different columns — must not collide, same guarantee the single-value
    path already has (test_pseudonymize_gives_different_tokens_for_same_value_in_different_columns)."""
    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)
    try:
        async with async_session() as session:
            batch_name = await pseudonymize_batch(session, tenant_id, "connA:patients:name", ["12345678901"], keys=keys)
            batch_nin = await pseudonymize_batch(session, tenant_id, "connA:patients:nin", ["12345678901"], keys=keys)
    finally:
        keys.zero()

    assert batch_name["12345678901"] != batch_nin["12345678901"]


async def test_pseudonymize_batch_with_no_values_makes_no_new_rows(tenant_id):
    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)
    try:
        async with async_session() as session:
            batch = await pseudonymize_batch(session, tenant_id, "connA:patients:name", ["", "", None or ""], keys=keys)
    finally:
        keys.zero()
    assert batch == {}


async def test_pseudonymize_batch_uses_a_constant_number_of_round_trips_regardless_of_row_count(tenant_id):
    """The whole point of batching: pseudonymize_batch()'s round-trip count must not grow with how
    many raw cells are passed in — only with how many DISTINCT values there are, and even then it's
    a small constant (1-3 queries total), not one-to-four queries PER value like pseudonymize()."""
    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)

    call_counts = {}

    async def _measure(n_cells: int, n_distinct: int) -> int:
        values = [f"provider-{i % n_distinct}" for i in range(n_cells)]
        async with async_session() as session:
            real_execute = session.execute
            count = 0

            async def _counting_execute(*args, **kwargs):
                nonlocal count
                count += 1
                return await real_execute(*args, **kwargs)

            session.execute = _counting_execute
            await pseudonymize_batch(session, tenant_id, f"col-{n_cells}-{n_distinct}", values, keys=keys)
        return count

    try:
        # 20 distinct values, first seen -> read + insert + commit(no-op query) + re-read = a few
        # queries total (constant), regardless of whether there are 20 or 2000 raw cells behind them.
        call_counts["few_cells"] = await _measure(n_cells=20, n_distinct=20)
        call_counts["many_cells_same_distinct_count"] = await _measure(n_cells=2000, n_distinct=20)
    finally:
        keys.zero()

    assert call_counts["few_cells"] == call_counts["many_cells_same_distinct_count"]
    assert call_counts["few_cells"] <= 3  # 1 read + 1 bulk insert + 1 re-read — not one per value


async def test_pseudonymize_batch_handles_more_distinct_values_than_one_query_chunk(tenant_id):
    """The exact bug hit in production on a real ~150k-row upload: a single `WHERE ... IN (...)`
    with one parameter per distinct value blows past Postgres's 32767-bound-parameter ceiling once
    a column has enough distinct identifying values (a near-unique id column, easily thousands of
    distinct values across many rows). 12,000 distinct values spans multiple
    `_MAX_PARAMS_PER_QUERY_CHUNK`-sized chunks (5000) on all three internal queries (initial read,
    bulk insert, re-read) — this must complete without error and resolve every single value."""
    async with async_session() as session:
        keys = await get_or_create_tenant_keys(session, tenant_id)
    try:
        values = [f"provider-{i}" for i in range(12_000)]
        async with async_session() as session:
            batch = await pseudonymize_batch(session, tenant_id, "connA:patients:id", values, keys=keys)

        assert len(batch) == 12_000
        assert len(set(batch.values())) == 12_000  # every distinct value got its own distinct token

        # Re-running resolves the SAME tokens (dedup survives being spread across chunks) — proves
        # this isn't just "didn't crash," the actual values are correct across the chunk boundary.
        async with async_session() as session:
            batch_again = await pseudonymize_batch(session, tenant_id, "connA:patients:id", values, keys=keys)
        assert batch == batch_again
    finally:
        keys.zero()


async def test_different_tenants_get_independent_tokens_for_the_same_value(tenant_id):
    other_tenant = uuid.uuid4()
    try:
        async with async_session() as session:
            token1 = await pseudonymize(session, tenant_id, "connA:patients:name", "Amina Bello")
            token2 = await pseudonymize(session, other_tenant, "connA:patients:name", "Amina Bello")
        assert token1 != token2
    finally:
        async with async_session() as session:
            await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == other_tenant))
            await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == other_tenant))
            await session.commit()
