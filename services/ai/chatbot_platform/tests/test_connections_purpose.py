"""
Tests for purpose-scoped connection primacy (alembic 016_add_connection_purpose.py).

Exercises the real _clear_primary_flag function directly rather than standing up a full
HTTP/auth harness, since that's what actually changed. The DB-level partial unique index itself
(Postgres-only syntax) isn't recreated on SQLite, so these tests prove the *Python-level* purpose
scoping is correct; the index is the belt to this suspenders, verified separately against real
Postgres.

Uses a locally-scoped SQLite fixture (org_db_session below) rather than the shared tests/
conftest.py db_session fixture: that fixture's Base.metadata.create_all() fails on SQLite for an
unrelated table (api_keys.scope is a Postgres ARRAY column SQLite's DDL compiler can't render) —
a pre-existing test-infrastructure issue affecting the whole shared fixture, not something
introduced here or in scope for this change. Creating only the two tables these tests actually
need sidesteps it.
"""

import uuid
from typing import AsyncGenerator

import pytest
import pytest_asyncio
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.api.v1.connections import _clear_primary_flag
from app.models.connection import OrgDbConnection
from app.models.organization import Organization


@compiles(JSONB, "sqlite")
def _jsonb_as_json_on_sqlite(element, compiler, **kw):
    """OrgDbConnection.extra_options is JSONB (Postgres-only); teach SQLite's compiler to treat
    it as plain JSON for these tests — functionally equivalent, and none of these tests touch
    that column anyway."""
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


def _make_connection(org_id, purpose: str, is_primary: bool) -> OrgDbConnection:
    return OrgDbConnection(
        id=uuid.uuid4(),
        org_id=org_id,
        display_name=f"{purpose}-{uuid.uuid4().hex[:6]}",
        db_type="mysql",
        purpose=purpose,
        host_encrypted="enc-host",
        port=3306,
        database_name_encrypted="enc-db",
        username_encrypted="enc-user",
        encrypted_password="enc-pw",
        encryption_key_id="key-1",
        is_primary=is_primary,
        status="active",
    )


@pytest.mark.asyncio
async def test_clear_primary_flag_only_affects_same_purpose(org_db_session):
    org_id = uuid.uuid4()
    analytics_conn = _make_connection(org_id, "analytics", is_primary=True)
    vetting_conn = _make_connection(org_id, "vetting", is_primary=True)
    org_db_session.add_all([analytics_conn, vetting_conn])
    await org_db_session.commit()

    # Clearing 'vetting' primaries must not touch the 'analytics' primary — this is the whole
    # point of alembic 016: an org can have one primary connection per purpose simultaneously.
    await _clear_primary_flag(org_id, "vetting", org_db_session)
    await org_db_session.commit()
    await org_db_session.refresh(analytics_conn)
    await org_db_session.refresh(vetting_conn)

    assert analytics_conn.is_primary is True
    assert vetting_conn.is_primary is False


@pytest.mark.asyncio
async def test_clear_primary_flag_clears_same_purpose(org_db_session):
    org_id = uuid.uuid4()
    old_primary = _make_connection(org_id, "vetting", is_primary=True)
    org_db_session.add(old_primary)
    await org_db_session.commit()

    await _clear_primary_flag(org_id, "vetting", org_db_session)
    await org_db_session.commit()
    await org_db_session.refresh(old_primary)

    assert old_primary.is_primary is False
