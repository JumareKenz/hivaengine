"""Proves the properties the capability contract is *supposed* to guarantee.

These aren't schema-shape assertions for their own sake — each test pins a specific promise made in
contracts/capability.py's module docstring, so that if someone later "simplifies" the descriptor
(e.g. by storing hand-written JSON Schema instead of the model classes), the guarantee that broke is
named in the failure.
"""

import pytest
from pydantic import BaseModel, ValidationError

from shared.fabric.contracts import (
    Capability,
    CapabilityContext,
    CapabilityDisabled,
    CapabilityError,
    CapabilityHealth,
    CapabilityRequest,
    CapabilityResult,
    CapabilityTimeout,
    HealthStatus,
    InvalidCapabilityGraph,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)
from shared.tests.fabric.conftest import EchoInput, make_descriptor


class TestDescriptor:
    def test_model_classes_are_not_serialized_but_their_schemas_are(self):
        """The descriptor crosses the wire; a Pydantic class cannot. Publishing the schema while
        keeping the class in-process is what lets the host validate and the SDK generate."""
        dumped = make_descriptor().model_dump()

        assert "input_model" not in dumped
        assert "output_model" not in dumped
        assert dumped["input_schema"]["required"] == ["message"]
        assert "echoed" in dumped["output_schema"]["properties"]

    def test_published_schema_and_runtime_validation_share_one_definition(self):
        """The no-drift guarantee: the schema handed to an SDK is generated from the very class the
        host validates against, so a payload the schema calls valid cannot be rejected at runtime."""
        descriptor = make_descriptor()

        assert descriptor.input_schema == descriptor.input_model.model_json_schema()

        valid = {"message": "hi", "repeat": 2}
        assert descriptor.input_model.model_validate(valid).repeat == 2

        with pytest.raises(ValidationError):
            descriptor.input_model.model_validate({"repeat": 2})  # missing required `message`

    def test_descriptor_is_immutable(self):
        """A registry hands the same descriptor object to every caller; a mutable one would let any
        of them silently rewrite another's view of the contract."""
        with pytest.raises(ValidationError):
            make_descriptor().name = "something.else"

    @pytest.mark.parametrize("bad_version", ["1.0", "v1.0.0", "1.0.0-rc1", "latest", ""])
    def test_rejects_non_semver_versions(self, bad_version):
        with pytest.raises(ValidationError):
            make_descriptor(version=bad_version)

    @pytest.mark.parametrize("bad_name", ["Data.Query", "data query", "1data", "data..query", "data."])
    def test_rejects_malformed_names(self, bad_name):
        with pytest.raises(ValidationError):
            make_descriptor(name=bad_name)

    @pytest.mark.parametrize(
        "name", ["data", "data.query", "claimify.vet_claim", "reporting.send_email", "a.b.c.d"]
    )
    def test_accepts_conventional_dotted_names(self, name):
        assert make_descriptor(name=name).name == name

    def test_sort_key_orders_versions_numerically_not_lexically(self):
        """`"10.0.0" < "9.0.0"` as strings — the bug this property exists to prevent, since the
        registry resolves "latest" by max(sort_key)."""
        versions = ["1.0.0", "10.0.0", "2.11.0", "2.2.0", "9.0.0"]
        ordered = sorted((make_descriptor(version=v) for v in versions), key=lambda d: d.sort_key)

        assert [d.version for d in ordered] == ["1.0.0", "2.2.0", "2.11.0", "9.0.0", "10.0.0"]

    def test_defaults_to_experimental_and_non_mutating(self):
        """Safe-by-default: an author who declares nothing gets the least-privileged, least-trusted
        classification rather than a stable, mutating one."""
        descriptor = make_descriptor()

        assert descriptor.stability is Stability.EXPERIMENTAL
        assert descriptor.permissions.mutating is False
        assert descriptor.permissions.requires_approval is False
        assert descriptor.permissions.required_roles == []

    def test_new_permission_and_metadata_fields_default_to_unset(self):
        """Phase 1.5 additions must be additive — every field defaults to "not declared," so a
        capability written before these fields existed behaves identically today."""
        descriptor = make_descriptor()

        assert descriptor.permissions.timeout_seconds is None
        assert descriptor.permissions.requires_phi_access is False
        assert descriptor.permissions.long_running is False
        assert descriptor.permissions.requires_gpu is False
        assert descriptor.dependencies == []
        assert descriptor.supported_connector_types == []
        assert descriptor.cost_estimate_usd is None
        assert descriptor.estimated_latency_ms is None

    def test_new_fields_round_trip_through_serialization(self):
        """These are exactly the fields a catalogue/SDK consumer reads — confirm they actually
        reach `model_dump()`, not just the Python object."""
        descriptor = make_descriptor(
            dependencies=["research.query"],
            supported_connector_types=["universal_sql"],
            cost_estimate_usd=0.02,
            estimated_latency_ms=450,
            permissions={"timeout_seconds": 30.0, "requires_phi_access": True, "long_running": True, "requires_gpu": True},
        )
        dumped = descriptor.model_dump()

        assert dumped["dependencies"] == ["research.query"]
        assert dumped["supported_connector_types"] == ["universal_sql"]
        assert dumped["cost_estimate_usd"] == 0.02
        assert dumped["estimated_latency_ms"] == 450
        assert dumped["permissions"]["timeout_seconds"] == 30.0
        assert dumped["permissions"]["requires_phi_access"] is True
        assert dumped["permissions"]["long_running"] is True
        assert dumped["permissions"]["requires_gpu"] is True


class TestCapabilityProtocol:
    def test_conforming_class_satisfies_protocol_without_inheriting(self, echo_capability):
        assert isinstance(echo_capability, Capability)

    def test_object_missing_health_does_not_satisfy_protocol(self):
        """Registration-time structural checking only helps if it actually rejects something."""

        class NoHealth:
            descriptor = make_descriptor()

            async def execute(self, request, ctx):  # pragma: no cover - never called
                ...

        assert not isinstance(NoHealth(), Capability)

    @pytest.mark.asyncio
    async def test_execute_returns_uniform_result(self, echo_capability, ctx):
        result = await echo_capability.execute(CapabilityRequest(payload={"message": "ab", "repeat": 3}), ctx)

        assert result.success is True
        assert result.output == {"echoed": "ababab"}
        assert result.capability == "test.echo"
        assert result.correlation_id == ctx.correlation_id

    @pytest.mark.asyncio
    async def test_health_needs_no_tenant_context(self, echo_capability):
        """health() takes no context by design — it answers "can this serve anyone", which a
        diagnostics endpoint must be able to ask without impersonating a tenant."""
        health = await echo_capability.health()

        assert health.status is HealthStatus.HEALTHY
        assert health.checked_at is not None


class TestCapabilityContext:
    def test_is_frozen(self, ctx):
        """Tenant scoping that a downstream call can widen isn't scoping."""
        with pytest.raises(ValidationError):
            ctx.tenant_id = "tenant-2"

    def test_correlation_id_is_always_present(self):
        assert CapabilityContext(tenant_id="t").correlation_id

    def test_distinct_contexts_get_distinct_correlation_ids(self):
        assert CapabilityContext(tenant_id="t").correlation_id != CapabilityContext(tenant_id="t").correlation_id

    def test_with_correlation_id_derives_a_copy_and_leaves_the_original_alone(self, ctx):
        adopted = ctx.with_correlation_id("inbound-trace-id")

        assert adopted.correlation_id == "inbound-trace-id"
        assert adopted.tenant_id == ctx.tenant_id
        assert ctx.correlation_id != "inbound-trace-id"

    def test_with_connection_id_derives_a_copy_and_leaves_the_original_alone(self, ctx):
        """Layer 4: LLM Ad Hoc Connection Disambiguation — sibling of with_correlation_id above,
        same immutability contract."""
        adopted = ctx.with_connection_id("conn-42")

        assert adopted.connection_id == "conn-42"
        assert adopted.tenant_id == ctx.tenant_id
        assert adopted.correlation_id == ctx.correlation_id
        assert ctx.connection_id != "conn-42"

    def test_attributes_stay_opaque(self):
        """Hosts enrich context without a core change; the core must not interpret what they add."""
        ctx = CapabilityContext(tenant_id="t", attributes={"conversation_id": "c1", "turn_id": "t1"})

        assert ctx.attributes["conversation_id"] == "c1"


class TestErrors:
    @pytest.mark.parametrize(
        ("error_cls", "code", "status"),
        [
            (PermissionDenied, "permission_denied", 403),
            (InvalidCapabilityInput, "invalid_input", 422),
            (CapabilityTimeout, "capability_timeout", 504),
            (CapabilityDisabled, "capability_disabled", 423),
            (InvalidCapabilityGraph, "invalid_capability_graph", 500),
        ],
    )
    def test_codes_and_statuses_are_part_of_the_contract(self, error_cls, code, status):
        """These are the API's public failure vocabulary — changing one is a breaking change, so
        they're pinned here rather than left to drift with an HTTP handler."""
        error = error_cls("nope")

        assert error.code == code
        assert error.status_code == status
        assert isinstance(error, CapabilityError)

    def test_details_survive_into_the_wire_form(self):
        info = PermissionDenied("insufficient role", required="org_admin", actual="org_viewer").to_info()

        assert info.code == "permission_denied"
        assert info.details == {"required": "org_admin", "actual": "org_viewer"}

    def test_error_info_embeds_in_a_result_without_pickling_an_exception(self):
        """A failure has to survive a checkpoint/resume pause and a process boundary, which an
        exception object would not."""
        result = CapabilityResult(
            success=False, capability="test.echo", version="1.0.0", error=PermissionDenied("no").to_info()
        )

        assert CapabilityResult.model_validate(result.model_dump()).error.code == "permission_denied"


class TestResultShapes:
    def test_success_is_explicit_not_inferred_from_absent_error(self):
        """A capability can succeed while warning; conflating the two forced every caller to write
        the same defensive check."""
        result = CapabilityResult(
            success=True, capability="test.echo", version="1.0.0", output={"echoed": "x"},
            warnings=["partial data: 2 of 5 sources timed out"],
        )

        assert result.success is True
        assert result.error is None
        assert result.warnings

    def test_paused_invocation_is_unfinished_not_successful(self):
        """An approval pause must never read as success — that's the failure mode that would let a
        gated action be treated as done before a human ever saw it."""
        result = CapabilityResult(
            success=False, capability="reporting.send_email", version="1.0.0",
            approval_id="appr-1", error=CapabilityError("waiting on approval").to_info(),
        )

        assert result.success is False
        assert result.approval_id == "appr-1"


class TestHealth:
    def test_unknown_is_the_default_never_healthy(self):
        """If health couldn't be determined, saying so beats asserting health nobody verified."""
        assert CapabilityHealth().status is HealthStatus.UNKNOWN

    def test_reports_which_upstream_is_impaired(self):
        health = CapabilityHealth(
            status=HealthStatus.DEGRADED, upstream={"admin_chat": "healthy", "postgres": "unhealthy"}
        )

        assert health.upstream["postgres"] == "unhealthy"
