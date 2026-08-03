"""
Route-level tests for app/api/v2/workflows.py, in the same style as
test_capability_invoke_rate_limit.py: the real rate-limit enforcement function and the real route
functions are exercised directly against fakes/in-memory registries, not over HTTP — no Postgres
required, matching this test file's siblings (test_capability_adapters.py, test_capability_host.py)
rather than the small minority of orchestrator tests that do need real Postgres.

Execution against a real capability (POST /workflows/execute's happy path) needs a real
CapabilityHost with a live audit session — that is covered by
orchestrator/scripts/e2e_verify_workflows.py against a throwaway live instance, not here. What IS
covered here is everything reachable without ever constructing a real host: listing, describing,
rate limiting, and every validation failure that happens before HostCapabilityInvoker is ever
touched (an unknown workflow name, a role mismatch) — including that `execute_workflow` never
reaches invocation when planning itself fails.
"""

from typing import ClassVar

import pytest
from fastapi import HTTPException
from pydantic import BaseModel

from app.api.v2.workflows import (
    WorkflowExecuteRequest,
    WorkflowValidateRequest,
    _enforce_execute_rate_limit,
    _execute_rate_limiter,
    _to_detail,
    _to_summary,
    describe_workflow,
    execute_workflow,
    list_workflows,
    validate_workflow,
)
from app.core.graph_state import UserContext
from shared.fabric.composition import WorkflowDefinition, WorkflowRegistry, WorkflowStep
from shared.fabric.contracts import CapabilityContext, CapabilityDescriptor, CapabilityNotFound, CapabilityPermissions, Stability


class _StepInput(BaseModel):
    value: str = ""


class _StepOutput(BaseModel):
    ok: bool = True


def _descriptor(name: str, required_roles: list[str] | None = None) -> CapabilityDescriptor:
    return CapabilityDescriptor(
        name=name, version="0.1.0", title=name, description="d", category="test",
        stability=Stability.STABLE,
        permissions=CapabilityPermissions(required_roles=required_roles or []),
        input_model=_StepInput, output_model=_StepOutput,
    )


class FakeHost:
    """Satisfies CapabilityIntrospector (describe/is_enabled/resolves_to) without any DB or real
    CapabilityHost — exactly the structural-typing property ADR-010 relies on, exercised here
    against a deliberately minimal fake rather than the real host."""

    def __init__(self, descriptors: dict[str, CapabilityDescriptor]) -> None:
        self._descriptors = descriptors

    def describe(self, name: str, version, ctx: CapabilityContext) -> CapabilityDescriptor:
        descriptor = self._descriptors.get(name)
        if descriptor is None:
            raise CapabilityNotFound(f"No capability {name!r}.", name=name)
        return descriptor

    async def is_enabled(self, name, version=None) -> bool:
        return True

    async def resolves_to(self, name):
        d = self._descriptors.get(name)
        return d.version if d else None


def _user(tenant_id: str = "wf-test-tenant", roles=None) -> UserContext:
    return UserContext(user_id="u1", tenant_id=tenant_id, roles=roles or ["org_admin"])


def _flow(name="test.flow", version="0.1.0", **overrides) -> WorkflowDefinition:
    base = dict(
        name=name, version=version, title="t", description="d",
        required_permissions=["org_admin"],
        steps=[WorkflowStep(id="s1", capability="a.cap")],
    )
    base.update(overrides)
    return WorkflowDefinition(**base)


def _registry(*definitions: WorkflowDefinition) -> WorkflowRegistry:
    registry = WorkflowRegistry()
    for d in definitions:
        registry.register(d)
    return registry


class FakeRequest:
    """Minimal stand-in for fastapi.Request — only `url.path` is read by to_context()."""

    class _URL:
        path = "/api/v2/workflows/execute"

    url = _URL()


class TestRateLimit:
    def test_within_burst_is_allowed(self):
        user = _user("wf-rate-allowed")
        for _ in range(_execute_rate_limiter._bucket.burst):
            _enforce_execute_rate_limit(user, "test.flow")  # must not raise

    def test_exceeding_burst_raises_429_with_typed_shape(self):
        user = _user("wf-rate-exceeded")
        for _ in range(_execute_rate_limiter._bucket.burst):
            _enforce_execute_rate_limit(user, "test.flow")

        with pytest.raises(HTTPException) as exc_info:
            _enforce_execute_rate_limit(user, "test.flow")

        assert exc_info.value.status_code == 429
        assert exc_info.value.detail["code"] == "rate_limited"

    def test_limit_is_scoped_per_tenant_and_per_workflow(self):
        exhausted = _user("wf-rate-scoped")
        for _ in range(_execute_rate_limiter._bucket.burst):
            _enforce_execute_rate_limit(exhausted, "test.flow")
        with pytest.raises(HTTPException):
            _enforce_execute_rate_limit(exhausted, "test.flow")

        _enforce_execute_rate_limit(_user("wf-rate-scoped-other"), "test.flow")
        _enforce_execute_rate_limit(exhausted, "test.other_flow")


class TestProjections:
    def test_summary_lists_step_ids_not_full_detail(self):
        definition = _flow(steps=[WorkflowStep(id="a", capability="x.y"), WorkflowStep(id="b", capability="x.z", depends_on=["a"])])
        summary = _to_summary(definition)
        assert summary.steps == ["a", "b"]
        assert not hasattr(summary, "steps_detail")

    def test_detail_includes_full_step_shape(self):
        definition = _flow(steps=[WorkflowStep(id="a", capability="x.y", depends_on=[])])
        detail = _to_detail(definition)
        assert detail.steps_detail[0].capability == "x.y"
        assert detail.expected_outputs == definition.expected_outputs


@pytest.mark.asyncio
class TestListAndDescribeRoutes:
    async def test_list_workflows_returns_every_registered_definition(self):
        registry = _registry(_flow(name="a.flow"), _flow(name="b.flow"))
        result = await list_workflows(workflows=registry)
        assert {s.name for s in result} == {"a.flow", "b.flow"}

    async def test_describe_returns_full_detail(self):
        registry = _registry(_flow())
        detail = await describe_workflow("test.flow", version=None, workflows=registry)
        assert detail.name == "test.flow"

    async def test_describe_unknown_workflow_raises_404(self):
        registry = _registry()
        with pytest.raises(HTTPException) as exc_info:
            await describe_workflow("ghost.flow", version=None, workflows=registry)
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["code"] == "workflow_not_found"


@pytest.mark.parametrize("route", [list_workflows, describe_workflow])
def test_list_and_describe_require_authentication(route):
    """Found by running the real E2E script against a live throwaway instance: an earlier version
    of these two routes had no `user` dependency at all, so GET /api/v2/workflows and
    GET /api/v2/workflows/{name} were reachable with no token — the only unauthenticated routes on
    the whole capability/workflow surface. Every other route in this module (and in
    capabilities.py) requires get_current_user; this pins that these two do too."""
    import inspect

    from app.core.auth import get_current_user

    params = inspect.signature(route).parameters
    assert "user" in params
    assert params["user"].default.dependency is get_current_user


@pytest.mark.asyncio
class TestValidateRoute:
    async def test_validate_succeeds_for_an_authorized_caller(self):
        registry = _registry(_flow())
        host = FakeHost({"a.cap": _descriptor("a.cap", required_roles=["org_admin"])})
        out = await validate_workflow(
            WorkflowValidateRequest(name="test.flow"), FakeRequest(), user=_user(roles=["org_admin"]),
            host=host, workflows=registry,
        )
        assert out.valid is True
        assert out.batches == [["s1"]]
        assert out.resolved_steps == {"s1": "a.cap@0.1.0"}

    async def test_validate_maps_workflow_validation_failed_to_422(self):
        """A workflow whose declared required_permissions drifts from its steps' real
        requirements must fail validation with the same typed shape as every other
        WorkflowError — not a bare 500."""
        registry = _registry(_flow(required_permissions=[]))  # wrong: a.cap needs org_admin
        host = FakeHost({"a.cap": _descriptor("a.cap", required_roles=["org_admin"])})

        with pytest.raises(HTTPException) as exc_info:
            await validate_workflow(
                WorkflowValidateRequest(name="test.flow"), FakeRequest(), user=_user(),
                host=host, workflows=registry,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "workflow_validation_failed"

    async def test_validate_unknown_workflow_raises_404_before_touching_the_host(self):
        registry = _registry()
        host = FakeHost({})
        with pytest.raises(HTTPException) as exc_info:
            await validate_workflow(
                WorkflowValidateRequest(name="ghost.flow"), FakeRequest(), user=_user(),
                host=host, workflows=registry,
            )
        assert exc_info.value.status_code == 404


@pytest.mark.asyncio
class TestExecuteRoutePreflightFailures:
    """Everything reachable without a real CapabilityHost/DB: execute_workflow must fail before
    ever constructing HostCapabilityInvoker when the workflow can't even be resolved or planned."""

    async def test_unknown_workflow_raises_404_and_never_invokes(self):
        registry = _registry()
        host = FakeHost({})
        with pytest.raises(HTTPException) as exc_info:
            await execute_workflow(
                WorkflowExecuteRequest(name="ghost.flow", variables={}), FakeRequest(),
                user=_user("wf-exec-preflight-1"), host=host, workflows=registry,
            )
        assert exc_info.value.status_code == 404

    async def test_planning_failure_raises_422_and_never_invokes(self):
        registry = _registry(_flow())
        host = FakeHost({})  # a.cap does not resolve
        with pytest.raises(HTTPException) as exc_info:
            await execute_workflow(
                WorkflowExecuteRequest(name="test.flow", variables={}), FakeRequest(),
                user=_user("wf-exec-preflight-2"), host=host, workflows=registry,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "workflow_validation_failed"
