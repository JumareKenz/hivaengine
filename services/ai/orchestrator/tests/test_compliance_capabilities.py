"""
Real Postgres exercise of `compliance.*` — mirrors test_audit_chain.py's own convention exactly:
async test functions on pytest-asyncio's session-scoped loop (never `asyncio.run()` inside a sync
`def`, which spins up a second event loop the module-level asyncpg pool isn't bound to and fails
with "attached to a different loop"), against the actual hiva_orchestrator database, no mocking of
the DB layer.

A real cross-tenant-leak regression test is included deliberately, not as an afterthought: getting
`CapabilityContext.tenant_id` (external org_id) -> `audit_events.tenant_id` (internal UUID)
translation wrong here is exactly the kind of bug that would silently leak one tenant's access
history into another tenant's compliance report.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest

from app.core.database import async_session
from app.fabric.compliance import AccessReportCapability, AccessReportInput, VerifyAuditIntegrityCapability
from app.governance.audit import AuditRepository
from app.repositories.tenant_repo import TenantRepository
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, PermissionDenied


def _ctx(org_id: str, roles: list[str] | None = None) -> CapabilityContext:
    return CapabilityContext(
        tenant_id=org_id, user_id="user-1", roles=roles or ["org_admin"], correlation_id="corr-1"
    )


async def _seed_tenant_with_events(org_id: str, n: int) -> uuid.UUID:
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        repo = AuditRepository(session)
        for i in range(n):
            await repo.record(
                tenant.tenant_id,
                "agent",
                f"actor-{i}",
                "tool_call:query_data",
                resource_type="claim",
                resource_id=f"claim-{i}",
                details={"secret_payload": f"should never leak in a report {i}"},
            )
        await session.commit()
        return tenant.tenant_id


@pytest.fixture
def org_id():
    return f"org-{uuid.uuid4()}"


class TestAccessReport:
    async def test_reports_real_seeded_events_excluding_details(self, org_id):
        await _seed_tenant_with_events(org_id, 3)

        capability = AccessReportCapability()
        result = await capability.execute(CapabilityRequest(payload={}), _ctx(org_id))

        assert result.success is True
        assert result.output["count"] == 3
        events = result.output["events"]
        assert len(events) == 3
        for event in events:
            assert "details" not in event
            assert event["resource_type"] == "claim"
            assert event["actor_type"] == "agent"

    def test_input_model_treats_explicit_null_limit_as_the_default(self):
        """Real bug caught live: an LLM-authored workflow invocation can supply {"limit": null} —
        a key present with an explicit None value, not an absent key — which the Composition
        Engine passes straight through (only an entirely-unsupplied $var. backs off to a
        capability's own Pydantic default, per engine.py's own _MISSING-sentinel docstring). A
        bare `int` field would reject this outright; this must fall back to the real default
        instead of crashing the step."""
        parsed = AccessReportInput.model_validate({"limit": None})
        assert parsed.limit == 100

    async def test_execute_tolerates_explicit_null_limit_from_a_workflow_payload(self, org_id):
        await _seed_tenant_with_events(org_id, 3)

        capability = AccessReportCapability()
        result = await capability.execute(CapabilityRequest(payload={"limit": None}), _ctx(org_id))

        assert result.success is True
        assert result.output["count"] == 3

    async def test_filters_by_actor_id(self, org_id):
        await _seed_tenant_with_events(org_id, 3)

        capability = AccessReportCapability()
        result = await capability.execute(
            CapabilityRequest(payload={"actor_id": "actor-1"}), _ctx(org_id)
        )

        assert result.success is True
        assert result.output["count"] == 1
        assert result.output["events"][0]["actor_id"] == "actor-1"

    async def test_second_tenant_never_sees_first_tenants_events(self, org_id):
        """The real security proof: two independently seeded tenants, queried with their own
        contexts, must never cross-contaminate."""
        other_org_id = f"org-{uuid.uuid4()}"
        await _seed_tenant_with_events(org_id, 2)
        await _seed_tenant_with_events(other_org_id, 5)

        capability = AccessReportCapability()
        first_result = await capability.execute(CapabilityRequest(payload={}), _ctx(org_id))
        second_result = await capability.execute(CapabilityRequest(payload={}), _ctx(other_org_id))

        assert first_result.output["count"] == 2
        assert second_result.output["count"] == 5
        first_ids = {e["event_id"] for e in first_result.output["events"]}
        second_ids = {e["event_id"] for e in second_result.output["events"]}
        assert first_ids.isdisjoint(second_ids)

    async def test_unregistered_tenant_raises_permission_denied(self):
        capability = AccessReportCapability()
        with pytest.raises(PermissionDenied):
            await capability.execute(
                CapabilityRequest(payload={}), _ctx(f"unregistered-{uuid.uuid4()}")
            )

    async def test_respects_limit(self, org_id):
        await _seed_tenant_with_events(org_id, 5)

        capability = AccessReportCapability()
        result = await capability.execute(CapabilityRequest(payload={"limit": 2}), _ctx(org_id))
        assert result.output["count"] == 2


class TestVerifyAuditIntegrity:
    async def test_reports_valid_for_untampered_chain(self, org_id):
        await _seed_tenant_with_events(org_id, 3)

        capability = VerifyAuditIntegrityCapability()
        result = await capability.execute(CapabilityRequest(payload={}), _ctx(org_id))

        assert result.success is True
        assert result.output["is_valid"] is True
        assert result.output["first_broken_event_id"] is None

    async def test_unregistered_tenant_raises_permission_denied(self):
        capability = VerifyAuditIntegrityCapability()
        with pytest.raises(PermissionDenied):
            await capability.execute(
                CapabilityRequest(payload={}), _ctx(f"unregistered-{uuid.uuid4()}")
            )
