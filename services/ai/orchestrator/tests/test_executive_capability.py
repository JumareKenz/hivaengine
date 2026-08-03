"""The thin capability wrapper around prioritize_claims_risk: registration, descriptor shape, and
that execute()/health() round-trip the pure function faithfully (the scoring logic itself is
covered by test_executive_priority.py)."""

import pytest

from app.fabric.executive import PrioritizeClaimsRiskCapability
from app.fabric.registry import build_capability_registry
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, HealthStatus, Stability


def _ctx(roles: list[str] | None = None) -> CapabilityContext:
    return CapabilityContext(
        tenant_id="tenant-1", user_id="user-1", roles=roles or ["org_admin"], correlation_id="corr-1"
    )


def test_registered_in_the_live_registry():
    registry = build_capability_registry()
    descriptor = registry.describe("executive.prioritize_claims_risk")
    assert descriptor.category == "executive"
    assert descriptor.stability == Stability.EXPERIMENTAL
    assert set(descriptor.permissions.required_roles) == {"org_admin", "org_viewer"}
    assert descriptor.permissions.mutating is False


@pytest.mark.asyncio
async def test_execute_round_trips_the_pure_function():
    capability = PrioritizeClaimsRiskCapability()
    request = CapabilityRequest(
        payload={
            "revenue_assessments": [
                {
                    "item": {"claim_id": "c1"},
                    "output": {"claim_id": "c1", "assessment": {"action": "REJECT"}},
                    "error": None,
                    "approval_required": False,
                }
            ],
            "anomaly_assessments": [],
        }
    )
    result = await capability.execute(request, _ctx())
    assert result.success is True
    assert result.correlation_id == "corr-1"
    assert result.output["count"] == 1
    assert result.output["ranked_claims"][0]["claim_id"] == "c1"
    assert result.output["ranked_claims"][0]["priority_score"] == 100.0


@pytest.mark.asyncio
async def test_health_is_always_healthy_no_upstream():
    health = await PrioritizeClaimsRiskCapability().health()
    assert health.status == HealthStatus.HEALTHY
