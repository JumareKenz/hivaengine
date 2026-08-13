"""
Proves the adapter genuinely reuses the existing connector layer rather than reimplementing it.

The fake connector below is for a domain HIVA has never touched, mirroring the approach already
established by `test_data_agent_domain_agnostic.py` — if the capability adapter had smuggled in any
assumption about health data, SQL, or DHIS2, a shipping-container connector would not work through it.
"""

import uuid

import pytest
from pydantic import ValidationError

from app.fabric import ConnectorCapability, QueryInput
from app.fabric.registry import build_capability_registry, register_connector_capabilities
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult, SchemaDescriptor
from app.tools.registry import ConnectorRegistry
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityRequest,
    CapabilityUnavailable,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)
from shared.fabric.registry import CapabilityRegistry


class FakeShippingConnector:
    """A domain HIVA has never touched. Records what it was asked, so the adapter's context
    translation can be asserted rather than assumed."""

    connector_type = "shipping_manifest"

    def __init__(self, result: ConnectorQueryResult | None = None, raises: Exception | None = None) -> None:
        self.result = result or ConnectorQueryResult(
            success=True,
            answer="3 containers are delayed at Apapa.",
            data=[{"container": "MSKU1234567", "status": "delayed"}],
            row_count=1,
            query_used="SELECT * FROM manifests WHERE status = 'delayed'",
            confidence=0.9,
            source="shipping_manifest",
            execution_ms=42,
        )
        self.raises = raises
        self.calls: list[tuple[str, ConnectorContext]] = []

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:  # pragma: no cover
        return SchemaDescriptor(connector_type=self.connector_type)

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        self.calls.append((natural_language_query, ctx))
        if self.raises:
            raise self.raises
        return self.result

    async def test_connection(self, ctx: ConnectorContext) -> bool:  # pragma: no cover
        return True


INTERNAL_TENANT_UUID = "3f2a1b4c-5d6e-4f70-8a9b-0c1d2e3f4a5b"


async def fake_tenant_resolver(external_org_id: str) -> str | None:
    """Stands in for the external org_id -> internal tenant UUID lookup, so these tests exercise the
    mapping logic without a database. `None` models a tenant with no bridge row."""
    return None if external_org_id == "unknown-org" else INTERNAL_TENANT_UUID


async def fake_connection_type_resolver(connection_id: str) -> str | None:
    """Stands in for the connection_id -> connector_type lookup, so these tests don't hit Postgres
    just because `ctx.connection_id` happens to be set. Defaults every known id ("conn-9", the
    fixture's default) to `FakeShippingConnector`'s own type, so tests unrelated to this feature
    are unaffected; `TestSupportedConnectorTypeEnforcement` supplies its own mismatched resolver to
    exercise the rejection path specifically."""
    return None if connection_id == "conn-unknown" else "shipping_manifest"


def make_capability(connector: FakeShippingConnector | None = None, **overrides) -> ConnectorCapability:
    kwargs = {
        "name": "logistics.query",
        "title": "Query shipping manifests",
        "description": "Ask about container manifests.",
        "category": "logistics",
        "tenant_resolver": fake_tenant_resolver,
        "connection_type_resolver": fake_connection_type_resolver,
    }
    kwargs.update(overrides)
    return ConnectorCapability(connector or FakeShippingConnector(), **kwargs)


@pytest.fixture
def ctx() -> CapabilityContext:
    return CapabilityContext(
        tenant_id="org-123", user_id="user-1", roles=["org_admin"],
        connection_id="conn-9", bearer_token="tok-abc",
    )


class TestAdapterWrapsAnyConnector:
    def test_a_connector_for_an_unknown_domain_becomes_a_capability_unmodified(self):
        """The domain-agnostic claim: no edit to the adapter, the connector, or the fabric core."""
        capability = make_capability()

        assert capability.descriptor.name == "logistics.query"
        assert capability.connector_type == "shipping_manifest"
        assert capability.descriptor.input_model is QueryInput

    @pytest.mark.asyncio
    async def test_execute_delegates_to_the_connector_and_maps_the_result(self, ctx):
        connector = FakeShippingConnector()
        capability = make_capability(connector)

        result = await capability.execute(CapabilityRequest(payload={"question": "any delays?"}), ctx)

        assert connector.calls[0][0] == "any delays?"
        assert result.success is True
        assert result.output["answer"] == "3 containers are delayed at Apapa."
        assert result.output["row_count"] == 1
        assert result.capability == "logistics.query"

    @pytest.mark.asyncio
    async def test_capability_context_translates_to_connector_context(self, ctx):
        """A dropped bearer_token would silently break every per-user-authorized upstream."""
        connector = FakeShippingConnector()

        await make_capability(connector).execute(CapabilityRequest(payload={"question": "q"}), ctx)
        _, connector_ctx = connector.calls[0]

        assert connector_ctx.connection_id == "conn-9"
        assert connector_ctx.user_bearer_token == "tok-abc"

    @pytest.mark.asyncio
    async def test_tenant_id_is_translated_to_the_internal_uuid_not_copied(self, ctx):
        """The bug this pins was found by running the API end-to-end, not by unit tests:
        CapabilityContext carries the external org_id, but every connector calls uuid.UUID() on
        what it receives, so copying it through raised "badly formed hexadecimal UUID string" deep
        inside the connector and surfaced as a misleading "could not be reached"."""
        connector = FakeShippingConnector()

        await make_capability(connector).execute(CapabilityRequest(payload={"question": "q"}), ctx)
        _, connector_ctx = connector.calls[0]

        assert ctx.tenant_id == "org-123"  # external claim, unchanged on the capability context
        assert connector_ctx.tenant_id == INTERNAL_TENANT_UUID
        uuid.UUID(connector_ctx.tenant_id)  # what the connector itself does; must not raise

    @pytest.mark.asyncio
    async def test_a_tenant_with_no_connections_gets_an_actionable_403(self):
        """Not a 503: no retry will ever fix an unknown tenant. Reachable when a capability is invoked
        outside the API path, where the audit sink has not already created the bridge row."""
        unknown_ctx = CapabilityContext(tenant_id="unknown-org", user_id="u1")

        with pytest.raises(PermissionDenied, match="not registered with this service"):
            await make_capability().execute(CapabilityRequest(payload={"question": "q"}), unknown_ctx)

    @pytest.mark.asyncio
    async def test_correlation_id_is_carried_onto_the_result(self, ctx):
        result = await make_capability().execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert result.correlation_id == ctx.correlation_id


class TestSupportedConnectorTypeEnforcement:
    """Auto-population and enforcement of `supported_connector_types` — the one new metadata field
    that gets real teeth rather than staying descriptive."""

    def test_descriptor_auto_populates_from_the_wrapped_connector(self):
        """Never hand-invented, so it can't drift from what the connector actually is."""
        assert make_capability().descriptor.supported_connector_types == ["shipping_manifest"]

    @pytest.mark.asyncio
    async def test_a_matching_connection_type_is_accepted(self, ctx):
        connector = FakeShippingConnector()

        result = await make_capability(connector).execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert result.success is True
        assert connector.calls  # the connector really was reached

    @pytest.mark.asyncio
    async def test_a_mismatched_connection_type_is_rejected_before_reaching_the_connector(self, ctx):
        """The whole point: catch a wrong-kind connection before wasting a real upstream call."""
        connector = FakeShippingConnector()

        async def wrong_type_resolver(connection_id: str) -> str | None:
            return "universal_sql"  # anything other than "shipping_manifest"

        capability = make_capability(connector, connection_type_resolver=wrong_type_resolver)

        with pytest.raises(InvalidCapabilityInput) as exc:
            await capability.execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert connector.calls == []  # never reached — rejected before the upstream call
        assert exc.value.details["actual_connector_type"] == "universal_sql"
        assert exc.value.details["supported_connector_types"] == ["shipping_manifest"]

    @pytest.mark.asyncio
    async def test_an_unknown_connection_id_is_not_rejected_here(self, ctx):
        """Absence is a connector-level concern (falling back to the tenant default, or the
        connector's own credential-resolution failure) — duplicating that judgment call here is
        how the two would eventually disagree. Only a *known* wrong-type connection is rejected."""
        connector = FakeShippingConnector()

        async def unknown_resolver(connection_id: str) -> str | None:
            return None

        capability = make_capability(connector, connection_type_resolver=unknown_resolver)

        result = await capability.execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert result.success is True
        assert connector.calls  # reached the connector; no rejection happened

    @pytest.mark.asyncio
    async def test_no_connection_id_skips_the_check_entirely(self):
        """A capability invoked against the tenant's default connection (no connection_id at all)
        has nothing to validate — the connector resolves its own default."""
        connector = FakeShippingConnector()
        ctx_no_connection = CapabilityContext(tenant_id="org-123", user_id="u1")

        async def exploding_resolver(connection_id: str) -> str | None:
            raise AssertionError("must not be called when ctx.connection_id is unset")

        capability = make_capability(connector, connection_type_resolver=exploding_resolver)

        result = await capability.execute(CapabilityRequest(payload={"question": "q"}), ctx_no_connection)

        assert result.success is True


class TestResultMapping:
    @pytest.mark.asyncio
    async def test_transport_and_payload_fields_are_not_duplicated(self, ctx):
        """`success`/`error`/`execution_ms` live on CapabilityResult only. Duplicating them inside
        `output` would let the two disagree and force callers to guess which is authoritative."""
        result = await make_capability().execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert result.execution_ms == 42
        assert "success" not in result.output
        assert "error" not in result.output
        assert "execution_ms" not in result.output

    @pytest.mark.asyncio
    async def test_connector_reported_failure_is_an_unsuccessful_result_not_an_exception(self, ctx):
        """A question that is simply unanswerable against a source is a legitimate outcome, and the
        caller should see the connector's own explanation."""
        connector = FakeShippingConnector(
            result=ConnectorQueryResult(success=False, error="No manifest table is configured.", source="x")
        )

        result = await make_capability(connector).execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert result.success is False
        assert "No manifest table is configured." in result.error.message

    @pytest.mark.asyncio
    async def test_connector_raising_becomes_a_typed_unavailable_error(self, ctx):
        """Distinguishable from a 500 so a caller knows it is worth retrying."""
        connector = FakeShippingConnector(raises=ConnectionRefusedError("upstream down"))

        with pytest.raises(CapabilityUnavailable) as exc:
            await make_capability(connector).execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert exc.value.status_code == 503
        assert exc.value.details["connector_type"] == "shipping_manifest"

    @pytest.mark.asyncio
    async def test_execution_ms_is_measured_when_the_connector_does_not_report_it(self, ctx):
        connector = FakeShippingConnector(
            result=ConnectorQueryResult(success=True, answer="ok", source="x", execution_ms=None)
        )

        result = await make_capability(connector).execute(CapabilityRequest(payload={"question": "q"}), ctx)

        assert result.execution_ms is not None


class TestInputValidation:
    def test_declared_input_model_rejects_an_empty_question(self):
        """The host validates against this model before execute() is reached, so the constraint is
        enforced once rather than in every capability."""
        with pytest.raises(ValidationError):
            QueryInput.model_validate({"question": ""})

    def test_published_schema_matches_the_validating_model(self):
        descriptor = make_capability().descriptor

        assert descriptor.input_schema["required"] == ["question"]
        assert descriptor.input_schema == QueryInput.model_json_schema()


class TestHealth:
    @pytest.mark.asyncio
    async def test_health_is_tenant_free_and_does_not_overclaim(self):
        """`Connector.test_connection` needs tenant credentials, which `health()` contractually does
        not have — so it must say what it actually verified rather than assert reachability."""
        health = await make_capability().health()

        assert health.status is HealthStatus.HEALTHY
        assert "not checked here" in health.detail
        assert health.upstream == {"shipping_manifest": "registered"}


class TestOrchestratorCatalogue:
    def test_registers_the_real_connectors_under_domain_names(self):
        """Names are the public contract, so they're dotted by domain — a caller asking `data.query`
        should not have to know which engine answers it."""
        connectors = ConnectorRegistry()
        connectors.register(FakeShippingConnector())
        registry = CapabilityRegistry()

        register_connector_capabilities(registry, connectors)

        # None of the real connector types are registered in this fake registry, so nothing is
        # registered — and crucially, it did not raise.
        assert len(registry) == 0

    def test_a_missing_connector_is_skipped_not_fatal(self, caplog):
        """A host configured without one connector must still serve the others."""
        registry = CapabilityRegistry()

        register_connector_capabilities(registry, ConnectorRegistry())

        assert "is not registered" in caplog.text

    def test_full_catalogue_builds_from_the_real_connector_registry(self):
        """Constructs the actual connectors the graph uses — no network calls happen at
        construction time, only at query time."""
        registry = build_capability_registry()

        # Exact pin on purpose: additions must be deliberate (Phase 2A added the claims.*
        # family; Phase 2 added the revenue_integrity.* composite, the knowledge.* family, the
        # reporting.* family, and the data.schema*/research.schema family; Phase 3 added
        # claims.prior_authorization_flag and revenue_integrity.portfolio_report — see
        # docs/platform/PHASE3-REVENUE-INTELLIGENCE.md; the Executive Copilot increment added
        # claims.list_recent, the claim-discovery capability; the Claims Risk Synthesis
        # increment added executive.prioritize_claims_risk, the only capability with no
        # upstream at all; the Clinical Documentation Intelligence increment added
        # cdi.terminology_lookup, real ICD-10-CM/PCS/LOINC lookup, and the Clinical Note Review
        # increment added cdi.terminology_search (free-text candidate search over the same real
        # data) — cdi.extract_concepts is deliberately absent from this pin: it only registers
        # when NLTK_DISABLE_IMPORT_SECURITY is set in the launch environment, which this test
        # suite's normal run doesn't set — see nlp_openmed_context.py's own deployment note),
        # and a capability silently vanishing from the catalogue is a bug. The Multi-Agent
        # Collaboration increment added the collaboration.* family — the first capabilities whose
        # own execute() makes an LLM call (app/fabric/collaboration.py). The Phase 4 Connectors
        # (FHIR) increment added data.query_fhir/data.schema_fhir — a 6th connector on the
        # existing generic Connector fabric (app/tools/connectors/fhir.py), zero new adapter code.
        # The Research + Compliance Intelligence increment added research.query_pubmed/
        # research.schema_pubmed — a 7th connector, the first with no per-tenant config at all
        # (NCBI's E-utilities is a fixed, keyless public API) — and the compliance.* family,
        # exposing the real, already-existing AuditRepository.verify_chain() tamper-evidence
        # primitive as a capability for the first time (app/fabric/compliance.py). A later,
        # customer-question-driven addition wired research.list_documents onto the SAME documents
        # connector — a real inventory (filename/status/size) over chatbot_platform's org-admin
        # document-management routes, distinct from research.schema's corpus-identity-only
        # contract (app/fabric/document_inventory.py). The HIVA Connect migration's
        # reidentification redesign added data.resolve_provider_names
        # (app/fabric/phi_resolve_provider_names.py) — batched, requires_approval=False,
        # provider_identifier-only resolution for routine report display, deliberately separate
        # from data.reidentify's single-token, human-approved, any-classification path; neither
        # capability decrypts anything in-process anymore (both mint a ticket redeemed directly
        # against the standalone resolver service on HIVA Connect, per ADR-011's 2026-08-06
        # updates) — this orchestrator (Contabo) is not BAA-covered.
        assert registry.names() == [
            "cdi.terminology_lookup",
            "cdi.terminology_search",
            "claimify.vet_claim",
            "claims.anomaly",
            "claims.drug_safety",
            "claims.eligibility",
            "claims.financial_impact",
            "claims.list_recent",
            "claims.price_integrity",
            "claims.prior_authorization_flag",
            "claims.quality_score",
            "claims.validate",
            "collaboration.clinical_specialist_opinion",
            "collaboration.revenue_specialist_opinion",
            "collaboration.synthesize_opinions",
            "compliance.access_report",
            "compliance.verify_audit_integrity",
            "data.confirm_phi_classification",
            "data.correct_dataset_vocabulary",
            "data.correct_upload_classification",
            "data.erase_user",
            "data.list_uploads",
            "data.query",
            "data.query_dhis2",
            "data.query_fhir",
            "data.query_rest_api",
            "data.query_uploads",
            "data.reidentify",
            "data.resolve_provider_names",
            "data.schema",
            "data.schema_dhis2",
            "data.schema_fhir",
            "data.schema_rest_api",
            "data.schema_uploads",
            "data.suggest_phi_classification",
            "executive.prioritize_claims_risk",
            "insight.compare_periods",
            "insight.correlate_datasets",
            "insight.executive_summary",
            "insight.generate_findings",
            "insight.prioritize_findings",
            "knowledge.answer",
            "reporting.render",
            "research.list_documents",
            "research.query",
            "research.query_pubmed",
            "research.schema",
            "research.schema_pubmed",
            "revenue_integrity.assess_claim",
            "revenue_integrity.portfolio_report",
        ]
        assert registry.resolve("data.query").connector_type == "universal_sql"
        assert registry.resolve("research.query").connector_type == "documents"

    def test_experimental_connectors_are_labelled_honestly(self):
        """rest_api's NL->endpoint translation is a single LLM call with no clarification loop (a
        known limitation in the service README), so it must not be advertised as stable."""
        registry = build_capability_registry()

        assert registry.describe("data.query_rest_api").stability is Stability.EXPERIMENTAL
