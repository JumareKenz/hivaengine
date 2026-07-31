"""
The host is where every cross-cutting guarantee is enforced, so these tests are mostly about
*ordering* and *failure* rather than the happy path: what gets recorded when a capability raises,
what happens when the broker is down, and what a caller is told when they lack a role.

Audit and events are in-memory fakes here — the real Postgres hash chain and real NATS delivery are
covered by tests/test_audit_chain.py and shared/tests/fabric/test_events_adapter.py respectively.
What this file pins is that the host *calls* them, in the right order, with the right content.
"""

import asyncio
from typing import ClassVar

import pytest
from pydantic import BaseModel, Field

from app.fabric.host import CapabilityHost, ORG_ROLE_HIERARCHY, effective_roles, is_authorized
from shared.fabric.contracts import (
    ApprovalRequired,
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityExecutionFailed,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    CapabilityTimeout,
    CapabilityUnavailable,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)
from shared.fabric.registry import CapabilityRegistry


class EchoInput(BaseModel):
    message: str
    times: int = Field(default=1)


class EchoOutput(BaseModel):
    echoed: str


def _descriptor(name="test.echo", version="1.0.0", **permissions) -> CapabilityDescriptor:
    return CapabilityDescriptor(
        name=name,
        version=version,
        title="Echo",
        description="Echoes input.",
        category="test",
        stability=Stability.STABLE,
        permissions=CapabilityPermissions(**permissions),
        input_model=EchoInput,
        output_model=EchoOutput,
    )


class EchoCapability:
    descriptor: ClassVar[CapabilityDescriptor] = _descriptor()

    def __init__(self, raises: Exception | None = None, health_raises: bool = False) -> None:
        self._raises = raises
        self._health_raises = health_raises
        self.received: list[CapabilityRequest] = []

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        self.received.append(request)
        if self._raises:
            raise self._raises
        parsed = EchoInput.model_validate(request.payload)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=EchoOutput(echoed=parsed.message * parsed.times).model_dump(),
        )

    async def health(self) -> CapabilityHealth:
        if self._health_raises:
            raise RuntimeError("health probe exploded")
        return CapabilityHealth(status=HealthStatus.HEALTHY)


class SlowCapability:
    """Genuinely sleeps — real cancellation is the claim under test, not a mocked TimeoutError."""

    descriptor: ClassVar[CapabilityDescriptor] = _descriptor(name="test.slow", timeout_seconds=0.05)

    def __init__(self, sleep_seconds: float = 1.0) -> None:
        self._sleep_seconds = sleep_seconds
        self.cancelled = False

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        try:
            await asyncio.sleep(self._sleep_seconds)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return CapabilityResult(success=True, capability=self.descriptor.name, version=self.descriptor.version)

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


class FakeAuditSink:
    def __init__(self, fails: bool = False) -> None:
        self.records = []
        self._fails = fails

    async def record(self, record) -> None:
        if self._fails:
            raise RuntimeError("audit write failed")
        self.records.append(record)

    @property
    def actions(self) -> list[str]:
        return [r.action for r in self.records]


class FakeEventPublisher:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event) -> None:
        self.events.append(event)

    @property
    def types(self) -> list[str]:
        return [e.type for e in self.events]


def build(capability=None, *, audit=None, events=None, descriptor=None):
    capability = capability or EchoCapability()
    if descriptor is not None:
        capability.descriptor = descriptor
    registry = CapabilityRegistry()
    registry.register(capability)
    audit = audit if audit is not None else FakeAuditSink()
    events = events if events is not None else FakeEventPublisher()
    return CapabilityHost(registry=registry, audit_sink=audit, events=events), capability, audit, events


@pytest.fixture
def ctx() -> CapabilityContext:
    return CapabilityContext(tenant_id="org-1", user_id="user-1", roles=["org_admin"])


class TestAuthorization:
    def test_org_admin_inherits_org_viewer(self):
        """shared.auth's RoleHierarchy says nothing about the org_* vocabulary these tokens actually
        carry, so without the orchestrator-local hierarchy an org_admin would be refused a
        capability requiring org_viewer."""
        assert "org_viewer" in effective_roles(["org_admin"])
        assert ORG_ROLE_HIERARCHY["org_admin"] == {"org_viewer"}

    def test_platform_hierarchy_is_still_honoured(self):
        """The two hierarchies compose; adopting one must not discard the other."""
        assert "claims:read" in effective_roles(["claims:admin"])

    def test_empty_required_roles_means_any_authenticated_member(self):
        assert is_authorized(_descriptor(), roles=[]) is True

    def test_missing_role_is_refused(self, ctx):
        assert is_authorized(_descriptor(required_roles=["platform:admin"]), ctx.roles) is False

    @pytest.mark.asyncio
    async def test_invoke_refuses_and_records_nothing(self, ctx):
        """A request that was never going to run must not leave an 'invoked' row implying it did."""
        host, _, audit, events = build(descriptor=_descriptor(required_roles=["platform:admin"]))

        with pytest.raises(PermissionDenied):
            await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

        assert audit.records == []
        assert events.events == []

    @pytest.mark.asyncio
    async def test_catalogue_hides_capabilities_the_caller_cannot_invoke(self, ctx):
        """Listing capabilities that would 403 is both a worse experience and a disclosure of what
        the tenant's other roles can reach."""
        host, _, _, _ = build(descriptor=_descriptor(required_roles=["platform:admin"]))

        assert host.catalogue(ctx) == []

    def test_describe_refuses_rather_than_confirming_existence(self, ctx):
        host, _, _, _ = build(descriptor=_descriptor(required_roles=["platform:admin"]))

        with pytest.raises(PermissionDenied):
            host.describe("test.echo", None, ctx)


class TestValidation:
    @pytest.mark.asyncio
    async def test_bad_payload_is_rejected_before_the_capability_runs(self, ctx):
        host, capability, audit, _ = build()

        with pytest.raises(InvalidCapabilityInput):
            await host.invoke("test.echo", CapabilityRequest(payload={"wrong": "field"}), ctx)

        assert capability.received == []
        assert audit.records == []

    @pytest.mark.asyncio
    async def test_declared_defaults_are_applied_once_by_the_host(self, ctx):
        """So each capability doesn't re-derive its own defaults — the model is the single source."""
        host, capability, _, _ = build()

        await host.invoke("test.echo", CapabilityRequest(payload={"message": "a"}), ctx)

        assert capability.received[0].payload == {"message": "a", "times": 1}


class TestApprovalGate:
    @pytest.mark.asyncio
    async def test_approval_gated_capability_is_refused_not_executed(self, ctx):
        """Fails closed. This surface deliberately implements no approval mechanism of its own — a
        second, subtly different gate is how a gated action eventually runs ungated."""
        host, capability, _, _ = build(descriptor=_descriptor(requires_approval=True, mutating=True))

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

        assert capability.received == []
        assert "action" in exc.value.message and "approval" in exc.value.message

    @pytest.mark.asyncio
    async def test_approval_refusal_names_the_endpoint_that_does_work(self, ctx):
        host, _, _, _ = build(descriptor=_descriptor(requires_approval=True))

        with pytest.raises(ApprovalRequired, match="/api/v2/conversations"):
            await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)


class TestAuditAndEventOrdering:
    @pytest.mark.asyncio
    async def test_success_records_invoked_then_succeeded(self, ctx):
        host, _, audit, events = build()

        await host.invoke("test.echo", CapabilityRequest(payload={"message": "hi"}), ctx)

        assert audit.actions == ["capability.invoked", "capability.succeeded"]
        assert events.types == ["capability.invoked", "capability.completed"]

    @pytest.mark.asyncio
    async def test_a_typed_failure_is_still_audited_before_it_propagates(self, ctx):
        """An action that failed still happened; losing the record because it errored would defeat
        the point of an audit trail."""
        host, _, audit, events = build(EchoCapability(raises=CapabilityUnavailable("upstream down")))

        with pytest.raises(CapabilityUnavailable):
            await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

        assert audit.actions == ["capability.invoked", "capability.failed"]
        assert events.types == ["capability.invoked", "capability.failed"]

    @pytest.mark.asyncio
    async def test_an_untyped_exception_is_wrapped_rather_than_escaping(self, ctx):
        """A capability raising something untyped is a bug in that capability; it must not escape to
        the transport layer or go unaudited."""
        host, _, audit, _ = build(EchoCapability(raises=ValueError("boom")))

        with pytest.raises(CapabilityExecutionFailed):
            await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

        assert audit.actions == ["capability.invoked", "capability.failed"]

    @pytest.mark.asyncio
    async def test_a_failed_audit_write_fails_the_invocation(self, ctx):
        """The port's contract. Running a capability with no record that it ran is not acceptable,
        so this must not degrade quietly."""
        host, capability, _, _ = build(audit=FakeAuditSink(fails=True))

        with pytest.raises(RuntimeError, match="audit write failed"):
            await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

        assert capability.received == []

    @pytest.mark.asyncio
    async def test_invoking_without_an_audit_sink_is_refused(self, ctx):
        """The sink is optional only so the read-only diagnostics sweep can be built without a DB
        session; invocation must never take that path."""
        registry = CapabilityRegistry()
        registry.register(EchoCapability())
        host = CapabilityHost(registry=registry, audit_sink=None, events=FakeEventPublisher())

        with pytest.raises(RuntimeError, match="without an audit sink"):
            await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

    @pytest.mark.asyncio
    async def test_events_carry_the_correlation_id_that_the_audit_row_carries(self, ctx):
        host, _, audit, events = build()

        await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

        assert {e.correlation_id for e in events.events} == {ctx.correlation_id}
        assert {r.correlation_id for r in audit.records} == {ctx.correlation_id}


class TestRedaction:
    @pytest.mark.asyncio
    async def test_secrets_in_a_payload_are_not_written_to_the_audit_row(self, ctx):
        """audit_events is append-only by grant, so a secret written into one cannot be removed
        afterwards."""

        class SecretInput(BaseModel):
            message: str
            api_key: str
            nested: dict = {}

        host, _, audit, _ = build(descriptor=_descriptor())
        host._registry.resolve("test.echo").descriptor = _descriptor().model_copy(
            update={"input_model": SecretInput}
        )

        await host.invoke(
            "test.echo",
            CapabilityRequest(payload={"message": "x", "api_key": "sk-live-123", "nested": {"password": "hunter2"}}),
            ctx,
        )
        recorded = audit.records[0].details["payload"]

        assert recorded["api_key"] == "***redacted***"
        assert recorded["nested"]["password"] == "***redacted***"
        assert recorded["message"] == "x"


class TestHealthAndDiagnostics:
    @pytest.mark.asyncio
    async def test_a_capability_whose_health_check_raises_is_unhealthy_not_unknown(self):
        host, _, _, _ = build(EchoCapability(health_raises=True))

        health = await host.health("test.echo")

        assert health.status is HealthStatus.UNHEALTHY
        assert "exploded" in health.detail

    @pytest.mark.asyncio
    async def test_diagnostics_reports_degraded_when_only_some_are_impaired(self):
        """So an operator can tell "one upstream is down" from "everything is down"."""
        healthy = EchoCapability()
        broken = EchoCapability(health_raises=True)
        broken.descriptor = _descriptor(name="test.broken")

        registry = CapabilityRegistry()
        registry.register(healthy)
        registry.register(broken)
        host = CapabilityHost(registry=registry, audit_sink=None, events=FakeEventPublisher())

        report = await host.diagnostics()

        assert report["status"] == "degraded"
        assert report["capabilities"]["test.broken@1.0.0"]["status"] == "unhealthy"
        assert report["capabilities"]["test.echo@1.0.0"]["status"] == "healthy"

    @pytest.mark.asyncio
    async def test_diagnostics_needs_no_audit_sink(self):
        """Requiring a DB session would make diagnostics fail exactly when the database is what's
        broken."""
        host, _, _, _ = build()
        host._audit = None

        assert (await host.diagnostics())["status"] == "healthy"


class TestResultEnrichment:
    @pytest.mark.asyncio
    async def test_missing_execution_time_and_correlation_id_are_filled_in(self, ctx):
        """A capability that doesn't bother reporting these still produces a result a caller can
        correlate and measure."""
        host, _, _, _ = build()

        result = await host.invoke("test.echo", CapabilityRequest(payload={"message": "x"}), ctx)

        assert result.execution_ms is not None
        assert result.correlation_id == ctx.correlation_id


class TestTimeoutEnforcement:
    """`asyncio.wait_for` is the enforcement mechanism, so the claim worth proving is real
    cancellation — that the capability's coroutine actually stops running, not merely that the
    host stops waiting for it. Every test here drives a capability that genuinely sleeps."""

    @pytest.mark.asyncio
    async def test_a_capability_that_outruns_its_timeout_is_genuinely_cancelled(self, ctx):
        slow = SlowCapability(sleep_seconds=1.0)
        host, _, audit, events = build(slow, descriptor=slow.descriptor)

        with pytest.raises(CapabilityTimeout) as exc:
            await host.invoke("test.slow", CapabilityRequest(payload={"message": "x"}), ctx)

        assert slow.cancelled is True  # not just "the host moved on" — the coroutine truly stopped
        assert exc.value.status_code == 504
        assert exc.value.details["timeout_seconds"] == 0.05

    @pytest.mark.asyncio
    async def test_timeout_is_audited_and_published_like_any_other_failure(self, ctx):
        slow = SlowCapability(sleep_seconds=1.0)
        host, _, audit, events = build(slow, descriptor=slow.descriptor)

        with pytest.raises(CapabilityTimeout):
            await host.invoke("test.slow", CapabilityRequest(payload={"message": "x"}), ctx)

        assert audit.actions == ["capability.invoked", "capability.failed"]
        assert audit.records[1].details["error"]["code"] == "capability_timeout"
        assert events.types == ["capability.invoked", "capability.failed"]

    @pytest.mark.asyncio
    async def test_a_capability_that_finishes_within_its_timeout_succeeds_normally(self, ctx):
        fast = SlowCapability(sleep_seconds=0.01)
        descriptor = _descriptor(name="test.fast_enough", timeout_seconds=1.0)
        host, _, _, _ = build(fast, descriptor=descriptor)

        result = await host.invoke("test.fast_enough", CapabilityRequest(payload={"message": "x"}), ctx)

        assert result.success is True
        assert fast.cancelled is False

    @pytest.mark.asyncio
    async def test_no_declared_timeout_means_no_ceiling(self, ctx):
        """timeout_seconds=None is the default for every capability written before this feature
        existed — confirms wait_for(..., timeout=None) really does behave as a plain await."""
        slow = SlowCapability(sleep_seconds=0.1)
        descriptor = _descriptor(name="test.unbounded")  # timeout_seconds defaults to None
        host, _, _, _ = build(slow, descriptor=descriptor)

        result = await host.invoke("test.unbounded", CapabilityRequest(payload={"message": "x"}), ctx)

        assert result.success is True

    @pytest.mark.asyncio
    async def test_a_capabilitys_own_bare_timeouterror_is_still_reported_as_capabilitytimeout(self, ctx):
        """Python 3.11+ unifies asyncio.TimeoutError with the builtin TimeoutError, so a capability
        whose own code raises a plain TimeoutError (its own upstream call timing out, say) is
        indistinguishable from `wait_for`'s own deadline firing — both are caught by the same
        clause. Confirmed by direct probe (asyncio.wait_for(bad(), timeout=None) really does let a
        bare TimeoutError propagate through unconverted) rather than assumed. Still surfaces as the
        SAME typed CapabilityTimeout, not a different, opaque execution_failed — a caller doesn't
        need to know which of the two actually happened to react correctly."""
        class RaisesBareTimeoutError:
            descriptor: ClassVar[CapabilityDescriptor] = _descriptor(name="test.bare_timeout")

            async def execute(self, request, ctx):
                raise TimeoutError("upstream httpx call timed out")

            async def health(self):
                return CapabilityHealth(status=HealthStatus.HEALTHY)

        host, _, audit, _ = build(RaisesBareTimeoutError())

        with pytest.raises(CapabilityTimeout):
            await host.invoke("test.bare_timeout", CapabilityRequest(payload={"message": "x"}), ctx)

        assert audit.actions == ["capability.invoked", "capability.failed"]

    @pytest.mark.asyncio
    async def test_no_declared_timeout_never_produces_a_nonsense_message(self, ctx):
        """The first draft of this feature's error message read "exceeded its Nones timeout" for
        exactly this case — a capability with no declared timeout_seconds that still raises a bare
        TimeoutError has, by definition, not exceeded a fabric deadline that was never set."""
        class RaisesBareTimeoutError:
            descriptor: ClassVar[CapabilityDescriptor] = _descriptor(name="test.bare_timeout_unset")

            async def execute(self, request, ctx):
                raise TimeoutError("some internal timeout, unrelated to the fabric")

            async def health(self):
                return CapabilityHealth(status=HealthStatus.HEALTHY)

        host, _, _, _ = build(RaisesBareTimeoutError())

        with pytest.raises(CapabilityTimeout) as exc:
            await host.invoke("test.bare_timeout_unset", CapabilityRequest(payload={"message": "x"}), ctx)

        assert "None" not in exc.value.message
        assert exc.value.details["timeout_seconds"] is None
