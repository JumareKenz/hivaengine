"""
Real Postgres exercise of the capability lifecycle admin machinery — proves the `capability_states`
table and its grants (migrations 55636a62df17/2ea383354ddd) actually work through the app's own
least-privileged role (`hiva_orchestrator_app`, the same role `async_session()` connects as), not
just that the migration applied. A unique capability name per test avoids collisions with any other
run sharing this database, matching test_audit_chain.py's per-test tenant_id isolation.
"""

import uuid
from typing import ClassVar

import pytest
from pydantic import BaseModel

from app.core.database import async_session
from app.fabric.adapters import PostgresLifecycleStore
from app.fabric.host import CapabilityHost
from app.repositories.capability_state_repo import CapabilityStateRepository
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDisabled,
    CapabilityHealth,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    Stability,
)
from shared.fabric.registry import CapabilityRegistry


def _name() -> str:
    # CapabilityDescriptor.name must match ^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$ — a bare hex
    # segment can start with a digit (e.g. "4a2..."), which fails that pattern. A fixed "v" prefix
    # on the random segment guarantees a leading letter regardless of what uuid4() produces. Found
    # by running the suite repeatedly, not by reading the regex: it passed by chance often enough
    # in isolation to look correct before failing here.
    return f"test.lifecycle.v{uuid.uuid4().hex[:10]}"


class _EchoInput(BaseModel):
    message: str


class _EchoOutput(BaseModel):
    echoed: str


class _LocalEcho:
    """A domain-free capability defined at module level, mirroring shared/tests/fabric/conftest.py's
    EchoCapability rather than importing the orchestrator's own EchoCapability, which lives inside a
    test module and isn't meant to be imported from elsewhere. One instance per test via a fresh
    unique `name`, so the class can't leak state between tests."""

    def __init__(self, name: str) -> None:
        self.descriptor = CapabilityDescriptor(
            name=name, version="1.0.0", title="Echo", description="Echoes input.", category="test",
            stability=Stability.STABLE, input_model=_EchoInput, output_model=_EchoOutput,
        )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = _EchoInput.model_validate(request.payload)
        return CapabilityResult(
            success=True, capability=self.descriptor.name, version=self.descriptor.version,
            output=_EchoOutput(echoed=parsed.message).model_dump(),
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


class _NullAudit:
    async def record(self, record) -> None:
        pass


class _NullEvents:
    async def publish(self, event) -> None:
        pass


class TestCapabilityStateRepository:
    async def test_no_row_means_get_returns_none(self):
        async with async_session() as session:
            state = await CapabilityStateRepository(session).get(_name(), "1.0.0")

        assert state is None

    async def test_set_enabled_really_persists_across_a_fresh_session(self):
        """Not just "the object was updated in memory" — a genuinely new session, a genuinely new
        query, confirming the row survived a commit."""
        name = _name()
        async with async_session() as session:
            await CapabilityStateRepository(session).set_enabled(
                name, "1.0.0", False, actor_id="admin-1", reason="incident-42"
            )
            await session.commit()

        async with async_session() as session:
            state = await CapabilityStateRepository(session).get(name, "1.0.0")

        assert state is not None
        assert state.enabled is False
        assert state.updated_by == "admin-1"
        assert state.reason == "incident-42"

    async def test_set_enabled_upserts_rather_than_duplicating_rows(self):
        """The unique constraint (capability_name, capability_version) is real — a second
        set_enabled for the same pair must update, not insert a second row."""
        name = _name()
        async with async_session() as session:
            repo = CapabilityStateRepository(session)
            await repo.set_enabled(name, "1.0.0", False, actor_id="admin-1", reason="first")
            await repo.set_enabled(name, "1.0.0", True, actor_id="admin-2", reason="resolved")
            await session.commit()

        async with async_session() as session:
            state = await CapabilityStateRepository(session).get(name, "1.0.0")

        assert state.enabled is True
        assert state.updated_by == "admin-2"  # the second write, not the first
        assert state.reason == "resolved"

    async def test_disabled_versions_is_a_real_bulk_query_not_per_version_lookups(self):
        name = _name()
        async with async_session() as session:
            repo = CapabilityStateRepository(session)
            await repo.set_enabled(name, "1.0.0", False, actor_id="a")
            await repo.set_enabled(name, "2.0.0", True, actor_id="a")  # explicitly enabled, not just absent
            await repo.set_enabled(name, "3.0.0", False, actor_id="a")
            await session.commit()

        async with async_session() as session:
            disabled = await CapabilityStateRepository(session).disabled_versions(name)

        assert disabled == {"1.0.0", "3.0.0"}

    async def test_disabled_versions_excludes_rows_with_no_record_at_all(self):
        """"No record" and "explicitly enabled" must be indistinguishable to every reader — this
        confirms disabled_versions only ever returns rows that are BOTH present AND disabled."""
        name = _name()

        async with async_session() as session:
            disabled = await CapabilityStateRepository(session).disabled_versions(name)

        assert disabled == set()

    async def test_a_different_capability_names_row_is_not_returned(self):
        """The unique constraint and the bulk query are both scoped by name — confirms no
        cross-capability leakage in either read path."""
        name_a, name_b = _name(), _name()
        async with async_session() as session:
            repo = CapabilityStateRepository(session)
            await repo.set_enabled(name_a, "1.0.0", False, actor_id="a")
            await session.commit()

        async with async_session() as session:
            assert await CapabilityStateRepository(session).get(name_b, "1.0.0") is None
            assert await CapabilityStateRepository(session).disabled_versions(name_b) == set()


class TestPostgresLifecycleStore:
    async def test_is_enabled_defaults_true_with_no_persisted_record(self):
        store = PostgresLifecycleStore()

        assert await store.is_enabled(_name(), "1.0.0") is True

    async def test_set_enabled_then_is_enabled_round_trips_through_real_commits(self):
        name = _name()
        store = PostgresLifecycleStore()

        await store.set_enabled(name, "1.0.0", False, actor_id="admin-1", reason="bad release")

        assert await store.is_enabled(name, "1.0.0") is False

    async def test_re_enabling_really_reverts_the_disabled_state(self):
        name = _name()
        store = PostgresLifecycleStore()

        await store.set_enabled(name, "1.0.0", False, actor_id="admin-1")
        await store.set_enabled(name, "1.0.0", True, actor_id="admin-2", reason="fixed")

        assert await store.is_enabled(name, "1.0.0") is True
        state = await store.describe(name, "1.0.0")
        assert state.updated_by == "admin-2"
        assert state.reason == "fixed"

    async def test_enabled_versions_bulk_check_against_real_data(self):
        name = _name()
        store = PostgresLifecycleStore()
        await store.set_enabled(name, "2.0.0", False, actor_id="admin-1", reason="broken")

        result = await store.enabled_versions(name, ["1.0.0", "2.0.0", "3.0.0"])

        assert result == {"1.0.0", "3.0.0"}  # 2.0.0 excluded; 1.0.0/3.0.0 have no record at all

    async def test_describe_reports_enabled_true_with_no_record(self):
        store = PostgresLifecycleStore()
        name = _name()

        state = await store.describe(name, "1.0.0")

        assert state.enabled is True
        assert state.updated_by is None
        assert state.reason is None

    async def test_full_round_trip_through_capabilityhost_against_real_postgres(self):
        """The end-to-end proof for this table: CapabilityHost.invoke, backed by the real
        PostgresLifecycleStore (not FakeLifecycleStore — unit-tested separately in
        test_capability_host.py), genuinely refuses a disabled capability."""
        name = _name()
        registry = CapabilityRegistry()
        registry.register(_LocalEcho(name))
        host = CapabilityHost(
            registry=registry, audit_sink=_NullAudit(), events=_NullEvents(),
            lifecycle=PostgresLifecycleStore(),
        )
        ctx = CapabilityContext(tenant_id="t1", user_id="u1")

        # Enabled by default — no row exists yet.
        result = await host.invoke(name, CapabilityRequest(payload={"message": "hi"}), ctx)
        assert result.success is True

        await host.set_enabled(name, "1.0.0", False, actor_id="admin-1", reason="incident-99")

        # Pinned specifically: this is what surfaces the per-version reason in the error message.
        # An unpinned call here would instead hit "every registered version is disabled" (only
        # one version exists), a distinct path already covered by
        # test_capability_host.py::test_every_version_disabled_is_reported_distinctly.
        with pytest.raises(CapabilityDisabled, match="incident-99"):
            await host.invoke(name, CapabilityRequest(payload={"message": "hi"}), ctx, version="1.0.0")
