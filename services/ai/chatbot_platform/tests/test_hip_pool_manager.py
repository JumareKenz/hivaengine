"""
Tests for HipPoolManager's connection resolution (app/core/hip_pool_manager.py) — the piece that
lets HivaTrace resolve an org's own registered claims database instead of the single hardcoded
global pool. Exercises _resolve_connection_row directly against a locally-scoped SQLite fixture
(see test_connections_purpose.py's module docstring for why this doesn't reuse the shared
tests/conftest.py db_session fixture — an unrelated pre-existing api_keys.scope/ARRAY
incompatibility breaks it on SQLite). Pool *construction* (real aiomysql.create_pool) is
verified separately against a real MySQL instance, not here — that's an infrastructure concern,
not a resolution-logic one.
"""

import uuid
from typing import AsyncGenerator

import pytest
import pytest_asyncio
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.core.hip_pool_manager import HipPoolManager
from app.models.connection import OrgDbConnection
from app.models.organization import Organization


@compiles(JSONB, "sqlite")
def _jsonb_as_json_on_sqlite(element, compiler, **kw):
    """OrgDbConnection.extra_options is JSONB (Postgres-only); treat it as plain JSON on SQLite
    for these tests — functionally equivalent, and none of these tests touch that column."""
    return "JSON"


@pytest_asyncio.fixture
async def org_db_session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(
            Organization.metadata.create_all,
            tables=[Organization.__table__, OrgDbConnection.__table__],
        )
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def _make_connection(org_id, *, purpose="vetting", is_primary=True, status="active") -> OrgDbConnection:
    return OrgDbConnection(
        id=uuid.uuid4(),
        org_id=org_id,
        display_name=f"conn-{uuid.uuid4().hex[:6]}",
        db_type="mysql",
        purpose=purpose,
        host_encrypted="enc-host",
        port=3306,
        database_name_encrypted="enc-db",
        username_encrypted="enc-user",
        encrypted_password="enc-pw",
        encryption_key_id="key-1",
        is_primary=is_primary,
        status=status,
    )


@pytest.mark.asyncio
async def test_resolves_primary_vetting_connection(org_db_session):
    org_id = uuid.uuid4()
    vetting_conn = _make_connection(org_id)
    analytics_conn = _make_connection(org_id, purpose="analytics")
    org_db_session.add_all([vetting_conn, analytics_conn])
    await org_db_session.commit()

    manager = HipPoolManager()
    row = await manager._resolve_connection_row(org_id, org_db_session, connection_id=None)

    assert row is not None
    assert row.id == vetting_conn.id
    assert row.purpose == "vetting"


@pytest.mark.asyncio
async def test_returns_none_when_no_vetting_connection_exists(org_db_session):
    org_id = uuid.uuid4()
    analytics_conn = _make_connection(org_id, purpose="analytics")
    org_db_session.add(analytics_conn)
    await org_db_session.commit()

    manager = HipPoolManager()
    row = await manager._resolve_connection_row(org_id, org_db_session, connection_id=None)

    assert row is None


@pytest.mark.asyncio
async def test_explicit_connection_id_must_still_be_vetting_purpose(org_db_session):
    org_id = uuid.uuid4()
    analytics_conn = _make_connection(org_id, purpose="analytics")
    org_db_session.add(analytics_conn)
    await org_db_session.commit()

    manager = HipPoolManager()
    row = await manager._resolve_connection_row(org_id, org_db_session, connection_id=analytics_conn.id)

    assert row is None


@pytest.mark.asyncio
async def test_ignores_inactive_and_other_org_connections(org_db_session):
    org_id = uuid.uuid4()
    other_org_id = uuid.uuid4()
    inactive_conn = _make_connection(org_id, status="inactive")
    other_orgs_conn = _make_connection(other_org_id)
    org_db_session.add_all([inactive_conn, other_orgs_conn])
    await org_db_session.commit()

    manager = HipPoolManager()
    row = await manager._resolve_connection_row(org_id, org_db_session, connection_id=None)

    assert row is None
