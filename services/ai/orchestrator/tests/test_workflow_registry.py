"""
Confirms the three real example workflows (app/fabric/workflows.py) validate against the actual
live CapabilityRegistry (app/fabric/registry.py's build_capability_registry()) — no fakes, same
spirit as test_capability_adapters.py's TestOrchestratorCatalogue exact-pin test. A workflow step
naming a capability that doesn't really exist, or a required_permissions declaration that has
drifted from what its steps actually require, must fail here — at test/build time — not be
discovered the first time someone actually executes it.

No Postgres needed: `CapabilityHost.describe()` is a pure registry lookup, and `is_enabled()`
defaults to NullLifecycleStore (everything enabled) when no lifecycle store is injected — exactly
the same "host built without lifecycle wiring behaves as if the feature doesn't exist" default
`CapabilityHost.__init__` already documents.
"""

import pytest

from app.fabric.host import CapabilityHost
from app.fabric.registry import build_capability_registry
from app.fabric.workflows import build_workflow_registry
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.composition import Planner
from shared.fabric.composition.errors import WorkflowValidationFailed
from shared.fabric.contracts import CapabilityContext


@pytest.fixture(scope="module")
def capability_host() -> CapabilityHost:
    return CapabilityHost(registry=build_capability_registry(), audit_sink=None, events=NullEventPublisher())


def _ctx(roles: list[str]) -> CapabilityContext:
    return CapabilityContext(tenant_id="wf-registry-test-tenant", user_id="test-user", roles=roles)


class TestExampleWorkflowsRegisterCleanly:
    def test_all_registered_workflows_are_present(self):
        registry = build_workflow_registry()
        assert registry.names() == [
            "cdi.clinical_note_review",
            "cdi.literature_review",
            "collaboration.case_review",
            "compliance.audit_review",
            "executive.claims_risk_briefing",
            "fhir.observation_terminology_lookup",
            "insight.compare_datasets",
            "insight.executive_briefing",
            "insight.period_comparison",
            "knowledge.investigation",
            "research.compare_corpora",
            "revenue_integrity.claim_assessment_and_report",
            "revenue_integrity.portfolio_briefing",
        ]

    def test_registering_twice_does_not_raise(self):
        """build_workflow_registry() is called by the lazy singleton; constructing it twice in one
        process (e.g. two test modules importing it) must not collide."""
        build_workflow_registry()
        build_workflow_registry()


@pytest.mark.asyncio
class TestClaimAssessmentAndReportPlansAgainstTheRealCatalogue:
    async def test_plans_for_an_org_admin(self, capability_host):
        registry = build_workflow_registry()
        definition = registry.resolve("revenue_integrity.claim_assessment_and_report")

        plan = await Planner(capability_host).plan(definition, _ctx(["org_admin"]))

        assert plan.batches == [["validate"], ["anomaly"], ["assess"], ["research"], ["report"]]
        assert plan.steps["validate"].descriptor.name == "claims.validate"
        assert plan.steps["anomaly"].descriptor.name == "claims.anomaly"
        assert plan.steps["assess"].descriptor.name == "revenue_integrity.assess_claim"
        assert plan.steps["research"].descriptor.name == "knowledge.answer"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        """The workflow declares read_only=True — this proves that declaration is actually true
        against the live descriptors, not merely asserted."""
        registry = build_workflow_registry()
        definition = registry.resolve("revenue_integrity.claim_assessment_and_report")
        assert definition.read_only is True

        plan = await Planner(capability_host).plan(definition, _ctx(["org_admin"]))
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_cannot_plan_it(self, capability_host):
        """claims.validate/claims.anomaly/revenue_integrity.assess_claim/knowledge.answer all
        require org_admin — a pure org_viewer token must fail planning, loudly."""
        registry = build_workflow_registry()
        definition = registry.resolve("revenue_integrity.claim_assessment_and_report")

        with pytest.raises(WorkflowValidationFailed):
            await Planner(capability_host).plan(definition, _ctx(["org_viewer"]))


@pytest.mark.asyncio
class TestKnowledgeInvestigationPlansAgainstTheRealCatalogue:
    async def test_plans_and_parallelizes_search_and_query(self, capability_host):
        registry = build_workflow_registry()
        definition = registry.resolve("knowledge.investigation")

        plan = await Planner(capability_host).plan(definition, _ctx(["org_admin"]))

        assert plan.batches == [["query", "search"], ["summary"]]
        assert plan.steps["search"].descriptor.name == "knowledge.answer"
        assert plan.steps["query"].descriptor.name == "data.query"
        assert plan.steps["summary"].descriptor.name == "reporting.render"


@pytest.mark.asyncio
class TestPortfolioBriefingPlansAgainstTheRealCatalogue:
    """The For-Each Fan-Out increment's demonstration workflow — proves the new `for_each` field
    on WorkflowStep plans cleanly against the real registry, same as any other step."""

    async def test_plans_for_an_org_admin(self, capability_host):
        registry = build_workflow_registry()
        definition = registry.resolve("revenue_integrity.portfolio_briefing")

        plan = await Planner(capability_host).plan(definition, _ctx(["org_admin"]))

        assert plan.batches == [["assess_each"], ["report"]]
        assert plan.steps["assess_each"].descriptor.name == "revenue_integrity.assess_claim"
        assert plan.steps["assess_each"].step.for_each == "$var.claim_ids"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        registry = build_workflow_registry()
        definition = registry.resolve("revenue_integrity.portfolio_briefing")
        assert definition.read_only is True

        plan = await Planner(capability_host).plan(definition, _ctx(["org_admin"]))
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_cannot_plan_it(self, capability_host):
        """revenue_integrity.assess_claim requires org_admin — a pure org_viewer token must fail
        planning, loudly, same as the other example workflow's own equivalent test."""
        registry = build_workflow_registry()
        definition = registry.resolve("revenue_integrity.portfolio_briefing")

        with pytest.raises(WorkflowValidationFailed):
            await Planner(capability_host).plan(definition, _ctx(["org_viewer"]))


@pytest.mark.asyncio
class TestClaimsRiskBriefingPlansAgainstTheRealCatalogue:
    """Executive Copilot increment's autonomous workflow — proves `claims.list_recent` (new
    capability) feeds two independent `for_each` steps in the same batch, each downstream of a
    single `discover` step, against the real registry."""

    async def test_plans_for_an_org_admin(self, capability_host):
        registry = build_workflow_registry()
        definition = registry.resolve("executive.claims_risk_briefing")

        plan = await Planner(capability_host).plan(definition, _ctx(["org_admin"]))

        assert plan.batches[0] == ["discover"]
        assert set(plan.batches[1]) == {"assess_each", "anomaly_each"}
        assert plan.batches[2] == ["prioritize"]
        assert plan.batches[3] == ["report"]
        assert plan.steps["discover"].descriptor.name == "claims.list_recent"
        assert plan.steps["assess_each"].descriptor.name == "revenue_integrity.assess_claim"
        assert plan.steps["assess_each"].step.for_each == "$steps.discover.claims"
        assert plan.steps["anomaly_each"].descriptor.name == "claims.anomaly"
        assert plan.steps["anomaly_each"].step.for_each == "$steps.discover.claims"
        assert plan.steps["prioritize"].descriptor.name == "executive.prioritize_claims_risk"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        registry = build_workflow_registry()
        definition = registry.resolve("executive.claims_risk_briefing")
        assert definition.read_only is True

        plan = await Planner(capability_host).plan(definition, _ctx(["org_admin"]))
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_cannot_plan_it(self, capability_host):
        """claims.list_recent/revenue_integrity.assess_claim/claims.anomaly all require
        org_admin — a pure org_viewer token must fail planning, loudly."""
        registry = build_workflow_registry()
        definition = registry.resolve("executive.claims_risk_briefing")

        with pytest.raises(WorkflowValidationFailed):
            await Planner(capability_host).plan(definition, _ctx(["org_viewer"]))


@pytest.mark.asyncio
class TestClinicalNoteReviewPlansAgainstTheRealCatalogue:
    """Wires cdi.extract_concepts and cdi.terminology_search together for the first time — proves
    a for_each step's source can be a PRIOR step's output field ($steps.extract.concepts), not
    just a $var., against the real registry.

    Every test here needs cdi.extract_concepts actually registered, which needs
    NLTK_DISABLE_IMPORT_SECURITY=1 in the launch environment (nlp_openmed_context.py's own
    deployment note) — this suite's normal run doesn't set it, same honest, environment-dependent
    posture hiva_cdi's own test_nlp_openmed_context.py already takes via pytest.importorskip.
    Skips cleanly rather than failing when that capability isn't registered."""

    async def _plan(self, capability_host, roles: list[str]):
        registry = build_workflow_registry()
        definition = registry.resolve("cdi.clinical_note_review")
        try:
            return definition, await Planner(capability_host).plan(definition, _ctx(roles))
        except WorkflowValidationFailed as exc:
            if "cdi.extract_concepts" in str(exc):
                pytest.skip("cdi.extract_concepts not registered — set NLTK_DISABLE_IMPORT_SECURITY=1 to run this")
            raise

    async def test_plans_for_an_org_admin(self, capability_host):
        _, plan = await self._plan(capability_host, ["org_admin"])

        assert plan.batches == [["extract"], ["candidates"], ["report"]]
        assert plan.steps["extract"].descriptor.name == "cdi.extract_concepts"
        assert plan.steps["candidates"].descriptor.name == "cdi.terminology_search"
        assert plan.steps["candidates"].step.for_each == "$steps.extract.concepts"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        definition, plan = await self._plan(capability_host, ["org_admin"])
        assert definition.read_only is True
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_can_plan_it(self, capability_host):
        """Unlike executive.claims_risk_briefing, every capability this workflow uses
        (cdi.extract_concepts, cdi.terminology_search, reporting.render) declares
        required_roles=[org_admin, org_viewer] — either role authorizes, so a pure org_viewer
        token must plan cleanly, not fail."""
        _, plan = await self._plan(capability_host, ["org_viewer"])
        assert plan.batches == [["extract"], ["candidates"], ["report"]]


@pytest.mark.asyncio
class TestCaseReviewPlansAgainstTheRealCatalogue:
    """Multi-Agent Collaboration: proves the batch shape that makes two independent LLM specialist
    opinions actually run in parallel — `clinical_opinion`/`revenue_opinion` must land in the SAME
    batch, not sequential ones, since that's what makes `asyncio.gather` (the Execution Engine's
    real concurrency, shared/fabric/composition/engine.py) actually overlap them in wall-clock
    time rather than merely being independently *authored*.

    Uses `cdi.extract_concepts`, same environment-dependent NLTK_DISABLE_IMPORT_SECURITY=1
    requirement and skip-cleanly posture as TestClinicalNoteReviewPlansAgainstTheRealCatalogue
    above — not repeated reasoning, same real constraint."""

    async def _plan(self, capability_host, roles: list[str]):
        registry = build_workflow_registry()
        definition = registry.resolve("collaboration.case_review")
        try:
            return definition, await Planner(capability_host).plan(definition, _ctx(roles))
        except WorkflowValidationFailed as exc:
            if "cdi.extract_concepts" in str(exc):
                pytest.skip("cdi.extract_concepts not registered — set NLTK_DISABLE_IMPORT_SECURITY=1 to run this")
            raise

    async def test_plans_for_an_org_admin_with_the_parallel_specialist_batch(self, capability_host):
        _, plan = await self._plan(capability_host, ["org_admin"])

        assert plan.batches == [
            ["assess", "extract"],
            ["clinical_opinion", "revenue_opinion"],
            ["synthesis"],
            ["report"],
        ]
        assert plan.steps["clinical_opinion"].descriptor.name == "collaboration.clinical_specialist_opinion"
        assert plan.steps["revenue_opinion"].descriptor.name == "collaboration.revenue_specialist_opinion"
        assert plan.steps["synthesis"].descriptor.name == "collaboration.synthesize_opinions"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        definition, plan = await self._plan(capability_host, ["org_admin"])
        assert definition.read_only is True
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_cannot_plan_it(self, capability_host):
        """Unlike cdi.clinical_note_review, this workflow's `assess` step uses
        revenue_integrity.assess_claim, which requires org_admin only (capabilities.py:97) — same
        situation as executive.claims_risk_briefing's own org_viewer test. A pure org_viewer token
        must fail planning, loudly, not silently skip the revenue side."""
        registry = build_workflow_registry()
        definition = registry.resolve("collaboration.case_review")
        with pytest.raises(WorkflowValidationFailed):
            await Planner(capability_host).plan(definition, _ctx(["org_viewer"]))


@pytest.mark.asyncio
class TestFhirObservationTerminologyLookupPlansAgainstTheRealCatalogue:
    """Phase 4 Connectors (FHIR) increment — proves data.query_fhir (a 6th connector on the
    existing generic Connector fabric) feeding cdi.terminology_lookup via for_each against the
    real registry. Unlike cdi.clinical_note_review/collaboration.case_review, none of this
    workflow's capabilities are NLTK-gated (cdi.terminology_lookup has no optional dependency,
    same as cdi.terminology_search) — this suite's normal run plans it directly, no skip needed."""

    async def _plan(self, capability_host, roles: list[str]):
        registry = build_workflow_registry()
        definition = registry.resolve("fhir.observation_terminology_lookup")
        return definition, await Planner(capability_host).plan(definition, _ctx(roles))

    async def test_plans_for_an_org_admin(self, capability_host):
        _, plan = await self._plan(capability_host, ["org_admin"])

        assert plan.batches == [["fetch"], ["lookup"], ["report"]]
        assert plan.steps["fetch"].descriptor.name == "data.query_fhir"
        assert plan.steps["lookup"].descriptor.name == "cdi.terminology_lookup"
        assert plan.steps["lookup"].step.for_each == "$steps.fetch.data"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        definition, plan = await self._plan(capability_host, ["org_admin"])
        assert definition.read_only is True
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_can_plan_it(self, capability_host):
        """data.query_fhir declares no required_roles (any authenticated tenant member) and
        cdi.terminology_lookup/reporting.render both declare [org_admin, org_viewer] — either
        role authorizes, so a pure org_viewer token must plan cleanly, not fail."""
        _, plan = await self._plan(capability_host, ["org_viewer"])
        assert plan.batches == [["fetch"], ["lookup"], ["report"]]


@pytest.mark.asyncio
class TestLiteratureReviewPlansAgainstTheRealCatalogue:
    """Research Intelligence (PubMed connector) increment — proves research.query_pubmed (a 7th
    connector, the first with no per-tenant config at all) feeding from cdi.extract_concepts'
    real output via for_each against the real registry, same prior-step-output-as-for_each-source
    shape cdi.clinical_note_review/fhir.observation_terminology_lookup already established.

    Every test here needs cdi.extract_concepts actually registered, same
    NLTK_DISABLE_IMPORT_SECURITY=1 environment-dependent posture as
    TestClinicalNoteReviewPlansAgainstTheRealCatalogue above. Skips cleanly when unregistered."""

    async def _plan(self, capability_host, roles: list[str]):
        registry = build_workflow_registry()
        definition = registry.resolve("cdi.literature_review")
        try:
            return definition, await Planner(capability_host).plan(definition, _ctx(roles))
        except WorkflowValidationFailed as exc:
            if "cdi.extract_concepts" in str(exc):
                pytest.skip("cdi.extract_concepts not registered — set NLTK_DISABLE_IMPORT_SECURITY=1 to run this")
            raise

    async def test_plans_for_an_org_admin(self, capability_host):
        _, plan = await self._plan(capability_host, ["org_admin"])

        assert plan.batches == [["extract"], ["search"], ["report"]]
        assert plan.steps["extract"].descriptor.name == "cdi.extract_concepts"
        assert plan.steps["search"].descriptor.name == "research.query_pubmed"
        assert plan.steps["search"].step.for_each == "$steps.extract.concepts"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        definition, plan = await self._plan(capability_host, ["org_admin"])
        assert definition.read_only is True
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_can_plan_it(self, capability_host):
        """cdi.extract_concepts declares [org_admin, org_viewer], research.query_pubmed declares
        no required_roles (any authenticated tenant member), reporting.render declares
        [org_viewer] — a pure org_viewer token must plan cleanly, not fail."""
        _, plan = await self._plan(capability_host, ["org_viewer"])
        assert plan.batches == [["extract"], ["search"], ["report"]]


@pytest.mark.asyncio
class TestAuditReviewPlansAgainstTheRealCatalogue:
    """Compliance Intelligence increment — proves compliance.access_report/
    compliance.verify_audit_integrity (exposing the real, already-existing
    AuditRepository.verify_chain() tamper-evidence primitive for the first time) against the real
    registry. `report`/`integrity` share a batch (no depends_on between them, genuinely
    independent reads) — the same "two independent reads in one batch" shape
    collaboration.case_review's clinical_opinion/revenue_opinion pairing established, except both
    are pure reads with no LLM call here."""

    async def _plan(self, capability_host, roles: list[str]):
        registry = build_workflow_registry()
        definition = registry.resolve("compliance.audit_review")
        return definition, await Planner(capability_host).plan(definition, _ctx(roles))

    async def test_plans_for_an_org_admin_with_the_parallel_read_batch(self, capability_host):
        _, plan = await self._plan(capability_host, ["org_admin"])

        assert plan.batches == [["integrity", "report"], ["render"]]
        assert plan.steps["report"].descriptor.name == "compliance.access_report"
        assert plan.steps["integrity"].descriptor.name == "compliance.verify_audit_integrity"
        assert plan.steps["render"].descriptor.name == "reporting.render"

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        definition, plan = await self._plan(capability_host, ["org_admin"])
        assert definition.read_only is True
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_cannot_plan_it(self, capability_host):
        """Unlike every other workflow in this suite, compliance.access_report and
        compliance.verify_audit_integrity both declare required_roles=[org_admin] ONLY — a
        deliberate, narrower-than-usual security posture (see app/fabric/compliance.py's own
        docstring). A pure org_viewer token must fail planning, loudly."""
        registry = build_workflow_registry()
        definition = registry.resolve("compliance.audit_review")
        with pytest.raises(WorkflowValidationFailed):
            await Planner(capability_host).plan(definition, _ctx(["org_viewer"]))


class TestCompareCorporaPlansAgainstTheRealCatalogue:
    """Multi-Connection Querying foundation — the first workflow whose steps carry a real
    per-step `connection_id` ($var. references, resolved by the Execution Engine at run time, not
    at plan time). `corpus_a`/`corpus_b` share a batch (no depends_on between them, genuinely
    independent reads against two different document connections) — the engine-level proof lives
    in shared/tests/fabric/test_composition_engine.py's TestPerStepConnectionId; this only proves
    the workflow itself plans correctly against the real, live capability registry."""

    async def _plan(self, capability_host, roles: list[str]):
        registry = build_workflow_registry()
        definition = registry.resolve("research.compare_corpora")
        return definition, await Planner(capability_host).plan(definition, _ctx(roles))

    async def test_plans_with_the_parallel_read_batch(self, capability_host):
        _, plan = await self._plan(capability_host, ["org_viewer"])

        assert plan.batches == [["corpus_a", "corpus_b"], ["report"]]
        assert plan.steps["corpus_a"].descriptor.name == "research.query"
        assert plan.steps["corpus_b"].descriptor.name == "research.query"
        assert plan.steps["report"].descriptor.name == "reporting.render"

    async def test_each_step_carries_its_own_connection_id_var_reference(self, capability_host):
        _, plan = await self._plan(capability_host, ["org_viewer"])

        assert plan.steps["corpus_a"].step.connection_id == "$var.connection_id_a"
        assert plan.steps["corpus_b"].step.connection_id == "$var.connection_id_b"
        assert plan.steps["report"].step.connection_id is None

    async def test_every_step_is_confirmed_non_mutating(self, capability_host):
        definition, plan = await self._plan(capability_host, ["org_viewer"])
        assert definition.read_only is True
        assert all(not step.descriptor.permissions.mutating for step in plan.steps.values())

    async def test_org_viewer_alone_can_plan_it(self, capability_host):
        """Real discrepancy `Planner.plan()`'s own cross-check caught live: the union of
        research.query ([]) and reporting.render (['org_viewer']) is just ['org_viewer'], NOT the
        usual ['org_admin', 'org_viewer'] pattern other workflows here declare — confirmed by
        reading the live registry, not assumed from the pattern (see app/fabric/workflows.py's
        _compare_corpora docstring)."""
        _, plan = await self._plan(capability_host, ["org_viewer"])
        assert plan.batches == [["corpus_a", "corpus_b"], ["report"]]
