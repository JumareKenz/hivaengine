"""
Real Postgres exercise of app/core/phi_key_manager.py — proves get_or_create_tenant_keys() offloads
its wrap/unwrap crypto calls to a thread instead of running them directly on the event loop. Those
calls are synchronous and, when Vault Transit is configured, do real blocking network I/O (hvac ->
requests) — calling them un-offloaded would freeze the ENTIRE event loop (every other concurrent
request on that worker process), not just the current task, for as long as Vault takes to respond.
Uses a fake, deliberately slow-but-synchronous PhiCrypto rather than a real slow Vault, so the test
is deterministic and fast regardless of what Vault happens to be configured in this environment.
"""

import asyncio
import os
import time
import uuid

import pytest
from sqlalchemy import delete

from app.core import bootstrap  # noqa: F401 — must import before any `shared.*` import, see its docstring
from app.core.database import async_session
from app.core.phi_key_manager import get_or_create_tenant_keys
from app.models.phi_token_vault import PhiTenantKey

_DELAY = 0.3


class _SlowSyncCrypto:
    """Synchronous, deliberately slow wrap/unwrap — stands in for a sluggish real Vault Transit
    round-trip without needing an actually-slow Vault available in this test environment."""

    def generate_key(self) -> bytearray:
        return bytearray(os.urandom(32))

    def wrap_dek(self, dek: bytearray, tenant_id: str) -> str:
        time.sleep(_DELAY)
        return "local:" + bytes(dek).hex()

    def wrap_hmac_key(self, key: bytearray, tenant_id: str) -> str:
        time.sleep(_DELAY)
        return "local:" + bytes(key).hex()

    def unwrap_dek(self, wrapped: str, tenant_id: str) -> bytearray:
        time.sleep(_DELAY)
        return bytearray(bytes.fromhex(wrapped.removeprefix("local:")))

    def unwrap_hmac_key(self, wrapped: str, tenant_id: str) -> bytearray:
        time.sleep(_DELAY)
        return bytearray(bytes.fromhex(wrapped.removeprefix("local:")))


@pytest.fixture
async def tenant_id():
    tid = uuid.uuid4()
    yield tid
    async with async_session() as session:
        await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tid))
        await session.commit()


async def test_get_or_create_tenant_keys_does_not_block_the_event_loop(tenant_id):
    crypto = _SlowSyncCrypto()

    # Pre-create the tenant key row (using the SAME fake crypto, so its "local:"-prefixed wrap
    # format round-trips through its own unwrap below) so the timed call takes the "unwrap an
    # existing row" branch — exactly 2 slow calls, a clean, predictable timing budget.
    async with async_session() as session:
        await get_or_create_tenant_keys(session, tenant_id, crypto=crypto)

    heartbeat_count = 0

    async def _heartbeat() -> None:
        nonlocal heartbeat_count
        for _ in range(15):
            await asyncio.sleep(0.03)
            heartbeat_count += 1

    started = time.monotonic()
    async with async_session() as session:
        (keys, _) = await asyncio.gather(
            get_or_create_tenant_keys(session, tenant_id, crypto=crypto),
            _heartbeat(),
        )
    elapsed = time.monotonic() - started

    assert bytes(keys.dek)  # the offloaded unwrap still produced real key material

    # 2 sequential-but-offloaded 0.3s calls = ~0.6s of crypto work; the 15x0.03s=0.45s heartbeat
    # fits entirely inside that window if (and only if) the crypto calls didn't block the loop.
    # If they had run directly on the loop instead, the heartbeat couldn't even start ticking until
    # all ~0.6s of blocking work finished, pushing total wall time to ~0.6s + 0.45s =~ 1.05s.
    assert heartbeat_count == 15, "heartbeat task never got to run — the event loop was blocked"
    assert elapsed < 0.85, f"took {elapsed:.2f}s — crypto calls appear to have blocked the event loop"
