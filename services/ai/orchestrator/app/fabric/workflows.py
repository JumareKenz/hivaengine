"""
The orchestrator's workflow catalogue: which declarative multi-capability workflows this host
serves, mirroring `app/fabric/registry.py`'s job for capabilities.

Two real example workflows only (docs/platform/PHASE4-COMPOSITION-ENGINE.md) — every step names a
capability this host actually has registered, verified against the live `CapabilityRegistry`
(`orchestrator/tests/test_workflow_registry.py`), not merely assumed. Registering a new workflow
is adding a `WorkflowDefinition` to this file, the same "edit adds a capability, not the core"
property `app/fabric/registry.py` already has for capabilities.

`required_permissions` on each definition below is the union of what its steps' resolved
descriptors actually declare — `Planner.plan()` re-derives and cross-checks this against the live
registry on every plan, so this file cannot silently drift from what its steps really require.
"""

import logging

from shared.fabric.composition import RetryPolicy, WorkflowDefinition, WorkflowRegistry, WorkflowStep

logger = logging.getLogger("hiva.fabric.workflows")


def _claim_assessment_and_report() -> WorkflowDefinition:
    """Revenue Integrity Assessment (PHASE4-COMPOSITION-ENGINE.md): validate a claim, surface
    anomalies, run the full revenue-integrity assessment, ground the resulting action against the
    tenant's knowledge base, and render one CSV report — five real capabilities composed
    declaratively, in place of a hand-written composite class. The user's illustrative step names
    (`claims.anomaly_detection`, `revenue.assess_claim`, `knowledge.search`, `reporting.generate`)
    don't exist; this uses the real, currently-registered names."""
    return WorkflowDefinition(
        name="revenue_integrity.claim_assessment_and_report",
        version="0.1.0",
        title="Assess a claim for revenue integrity and render a report",
        description=(
            "Validates a claim, surfaces price/dosage anomalies, runs the composite "
            "revenue-integrity assessment, grounds the resulting action against the tenant's "
            "knowledge base, and renders one CSV report of the outcome."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["assess", "research", "report"],
        owner="hiva-composition-engine",
        tags=["revenue-integrity", "example-workflow"],
        steps=[
            WorkflowStep(
                id="validate",
                capability="claims.validate",
                input={"claim_id": "$var.claim_id", "include_ai_recommendation": False},
            ),
            WorkflowStep(
                id="anomaly",
                capability="claims.anomaly",
                input={"claim_id": "$var.claim_id"},
                depends_on=["validate"],
            ),
            WorkflowStep(
                id="assess",
                capability="revenue_integrity.assess_claim",
                input={"claim_id": "$var.claim_id"},
                depends_on=["anomaly"],
                retry=RetryPolicy(max_attempts=2, backoff_seconds=1.0),
                timeout_seconds=300.0,
            ),
            WorkflowStep(
                id="research",
                capability="knowledge.answer",
                input={"question": "$var.research_question"},
                depends_on=["assess"],
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Revenue Integrity Assessment",
                    "format": "csv",
                    "columns": [
                        "claim_id",
                        "action",
                        "degraded",
                        "rationale",
                        "knowledge_answer",
                        "knowledge_confidence",
                    ],
                    "data": [
                        {
                            "claim_id": "$steps.assess.claim_id",
                            "action": "$steps.assess.assessment.action",
                            "degraded": "$steps.assess.assessment.degraded",
                            "rationale": "$steps.assess.assessment.rationale",
                            "knowledge_answer": "$steps.research.answer",
                            "knowledge_confidence": "$steps.research.confidence_score",
                        }
                    ],
                },
                depends_on=["assess", "research"],
            ),
        ],
    )


def _knowledge_investigation() -> WorkflowDefinition:
    """Knowledge Investigation (PHASE4-COMPOSITION-ENGINE.md): the user's `knowledge.search ->
    Universal Query -> Generate Summary`. "Universal Query" is `data.query`; there is no separate
    "Generate Summary" capability — `knowledge.answer`'s own `answer` field already IS the
    grounded natural-language summary, so this workflow's last step renders that summary plus the
    query result as a document instead of inventing a second summarization capability."""
    return WorkflowDefinition(
        name="knowledge.investigation",
        version="0.1.0",
        title="Answer a question from the knowledge base and cross-check structured data",
        description=(
            "Answers a question against the tenant's document corpus and, in parallel, answers a "
            "related question against the tenant's connected structured data, then renders both "
            "as one summary document."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["search", "query", "summary"],
        owner="hiva-composition-engine",
        tags=["knowledge", "data", "example-workflow"],
        steps=[
            WorkflowStep(
                id="search",
                capability="knowledge.answer",
                input={"question": "$var.question"},
            ),
            WorkflowStep(
                id="query",
                capability="data.query",
                input={"question": "$var.data_question"},
            ),
            WorkflowStep(
                id="summary",
                capability="reporting.render",
                input={
                    "title": "Knowledge Investigation Summary",
                    "format": "csv",
                    "columns": [
                        "question",
                        "answer",
                        "confidence_level",
                        "data_question",
                        "data_answer",
                        "data_confidence",
                    ],
                    "data": [
                        {
                            "question": "$var.question",
                            "answer": "$steps.search.answer",
                            "confidence_level": "$steps.search.confidence_level",
                            "data_question": "$var.data_question",
                            "data_answer": "$steps.query.answer",
                            "data_confidence": "$steps.query.confidence",
                        }
                    ],
                },
                depends_on=["search", "query"],
            ),
        ],
    )


def _portfolio_briefing() -> WorkflowDefinition:
    """Portfolio Briefing (For-Each Fan-Out increment): generalizes
    `revenue_integrity.portfolio_report`'s own hand-rolled `asyncio.gather` loop over a
    caller-supplied `claim_ids` list into a real, declarative `for_each` step — proving the
    Composition Engine's new fan-out primitive (`shared/fabric/composition/engine.py`) against a
    registered workflow, reachable through the same `POST /api/v2/workflows/execute` path every
    other workflow already uses. Same honest scope as `portfolio_report`: this assesses the
    claims you give it, it does not discover your book of business.

    `report`'s `data` reads `"$steps.assess_each.items"`, not a bare `"$steps.assess_each"` —
    `CapabilityResult.output` is contractually `dict[str, Any] | None` (shared/fabric/contracts),
    so a for-each step's aggregate rows live under its own `items` field, not the raw output
    itself. No per-item field projection exists (a real, stated non-goal of the primitive itself,
    not specific to this workflow) — each row's `output` cell is the claim's raw nested
    assessment JSON, not a flattened column."""
    return WorkflowDefinition(
        name="revenue_integrity.portfolio_briefing",
        version="0.1.0",
        title="Assess a set of claims and render one aggregate briefing",
        description=(
            "Assesses a caller-supplied list of claims (each via revenue_integrity.assess_claim, "
            "run with bounded concurrency) and renders one CSV report — one row per claim, "
            "including any that failed to assess."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["assess_each", "report"],
        owner="hiva-composition-engine",
        tags=["revenue-integrity", "for-each", "example-workflow"],
        steps=[
            WorkflowStep(
                id="assess_each",
                capability="revenue_integrity.assess_claim",
                for_each="$var.claim_ids",
                input={"claim_id": "$item"},
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Revenue Integrity Portfolio Briefing",
                    "format": "csv",
                    "columns": ["item", "output", "error"],
                    "data": "$steps.assess_each.items",
                },
                depends_on=["assess_each"],
            ),
        ],
    )


def _claims_risk_briefing() -> WorkflowDefinition:
    """Executive Copilot: the first AUTONOMOUS claims worry briefing — no caller-supplied
    claim_ids, unlike `portfolio_briefing`. `discover` calls the `claims.list_recent` capability
    (backed by GET /api/v1/vetting/claims), which closes the "no upstream route exists to list a
    tenant's whole claim book" gap `revenue_integrity.portfolio_report`'s own docstring names.

    Two independent `for_each` steps share one batch (`assess_each`/`anomaly_each`, both
    depending only on `discover`) — two concurrent fan-outs in one workflow, each with its own
    bounded `asyncio.Semaphore`. A `prioritize` step (`executive.prioritize_claims_risk`, Claims
    Risk Synthesis increment) then joins both aggregates by claim_id into one descending-ranked
    list, closing the gap v1 deliberately left open ("no join primitive exists at the template
    layer to combine two independent for-each aggregates into one row per claim" — that primitive
    now exists as its own capability, not template-layer magic, so a single report step still just
    reads `$steps.prioritize.ranked_claims` like any other step's output). One CSV report, not two.

    Still deliberately NOT what the full "Executive Copilot" roadmap item describes: outbreaks,
    staffing shortages, stockouts, and districts-needing-intervention have no capabilities behind
    them anywhere in this codebase (confirmed by direct investigation), so this covers exactly
    the two worry categories that are real today — revenue leakage and claims anomalies."""
    return WorkflowDefinition(
        name="executive.claims_risk_briefing",
        version="0.2.0",
        title="Discover recent claims and brief on revenue leakage and anomalies",
        description=(
            "Lists claims submitted since a given time for the tenant's linked HIP agency, "
            "assesses each for revenue-integrity risk and anomalous patterns (bounded "
            "concurrency, no caller-supplied claim list needed), ranks them by combined risk, "
            "and renders one CSV report of the claims most worth reviewing today."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["discover", "assess_each", "anomaly_each", "prioritize", "report"],
        owner="hiva-composition-engine",
        tags=["revenue-integrity", "claims", "for-each", "executive-copilot"],
        steps=[
            WorkflowStep(
                id="discover",
                capability="claims.list_recent",
                input={"since": "$var.since", "limit": "$var.limit"},
            ),
            WorkflowStep(
                id="assess_each",
                capability="revenue_integrity.assess_claim",
                for_each="$steps.discover.claims",
                input={"claim_id": "$item.claim_id"},
                depends_on=["discover"],
            ),
            WorkflowStep(
                id="anomaly_each",
                capability="claims.anomaly",
                for_each="$steps.discover.claims",
                input={"claim_id": "$item.claim_id"},
                depends_on=["discover"],
            ),
            WorkflowStep(
                id="prioritize",
                capability="executive.prioritize_claims_risk",
                input={
                    "revenue_assessments": "$steps.assess_each.items",
                    "anomaly_assessments": "$steps.anomaly_each.items",
                },
                depends_on=["assess_each", "anomaly_each"],
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Claims Risk Briefing — Ranked",
                    "format": "csv",
                    "columns": [
                        "claim_id",
                        "priority_score",
                        "revenue_action",
                        "anomaly_count",
                        "max_price_variance_pct",
                        "reasons",
                    ],
                    "data": "$steps.prioritize.ranked_claims",
                },
                depends_on=["prioritize"],
            ),
        ],
    )


def _clinical_note_review() -> WorkflowDefinition:
    """Wires the Clinical Documentation Intelligence increment's two capabilities together for
    the first time: `extract` (cdi.extract_concepts) finds clinical entities in free text, each
    already carrying real negation/temporality/attribution status; `candidates` fans out
    (`for_each`) over those entities into `cdi.terminology_search` — free-text substring search
    against a caller-chosen terminology system, since `concept_id` is always null on an extracted
    concept (an explicit prior decision — this platform does not do real entity linking) and
    `cdi.terminology_lookup`'s exact-code lookup has nothing to chain on without one.

    Deliberately named and described as CANDIDATE matches throughout, never a coding assignment:
    substring matching against display names is a much weaker signal than real entity linking,
    and this workflow must not imply it did something it didn't."""
    return WorkflowDefinition(
        name="cdi.clinical_note_review",
        version="0.1.0",
        title="Extract clinical findings from a note and suggest candidate codes",
        description=(
            "Extracts clinical entities from free text (each with negation/temporality/"
            "attribution status), searches a chosen terminology system for candidate code "
            "matches by name for each entity, and renders one CSV report of extracted findings "
            "alongside their candidate matches for a human to review — not a coding assignment."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["extract", "candidates", "report"],
        owner="hiva-composition-engine",
        tags=["clinical", "cdi", "nlp", "terminology", "for-each"],
        steps=[
            WorkflowStep(
                id="extract",
                capability="cdi.extract_concepts",
                input={"text": "$var.text"},
            ),
            WorkflowStep(
                id="candidates",
                capability="cdi.terminology_search",
                for_each="$steps.extract.concepts",
                input={"system": "$var.system", "term": "$item.text"},
                depends_on=["extract"],
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Clinical Note Review — Extracted Concepts & Candidate Terminology Matches",
                    "format": "csv",
                    "columns": ["item", "output", "error"],
                    "data": "$steps.candidates.items",
                },
                depends_on=["candidates"],
            ),
        ],
    )


def _case_review() -> WorkflowDefinition:
    """Multi-Agent Collaboration: two independent LLM personas (`collaboration.*`,
    app/fabric/collaboration.py) reason over the same case from two angles that never see each
    other's findings — clinical documentation quality (`clinical_opinion`, over `extract`'s real
    negation/temporality-aware concepts) and revenue/billing risk (`revenue_opinion`, over
    `assess`'s real revenue-integrity assessment) — then `synthesis` reconciles both into one
    verdict, explicitly naming agreement and disagreement rather than averaging them away.

    `extract`/`assess` share a batch (no `depends_on` between them) and so do `clinical_opinion`/
    `revenue_opinion` (each depends only on its own upstream signal, not on the other) — the
    Execution Engine's own `asyncio.gather` per batch (shared/fabric/composition/engine.py) is what
    makes the two specialist LLM calls genuinely run in parallel, not a new primitive built for
    this workflow. What IS new here is putting two independent LLM-authored judgments in that
    batch together, and reconciling them with a third LLM call rather than deterministic scoring
    (contrast `executive.claims_risk_briefing`'s `prioritize` step, which merges two RAW capability
    outputs with pure arithmetic — `synthesis` here merges two OPINIONS).

    No `continue_on_error` anywhere: the Execution Engine skips a step if any of its `depends_on`
    has failed, regardless of `continue_on_error` (it only suppresses a workflow-wide halt, not a
    per-step skip) — so there is no partial-input case for `synthesis` to gracefully handle, same
    fail-closed shape every other multi-step workflow in this codebase already has."""
    return WorkflowDefinition(
        name="collaboration.case_review",
        version="0.1.0",
        title="Review a case from two independent specialist angles and reconcile them",
        description=(
            "Independently extracts clinical findings from a note and assesses a claim for "
            "revenue-integrity risk, forms two independent specialist opinions (clinical "
            "documentation, revenue integrity) that never see each other's reasoning, then "
            "reconciles both into one recommendation naming agreements and disagreements."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=[
            "extract", "assess", "clinical_opinion", "revenue_opinion", "synthesis", "report",
        ],
        owner="hiva-composition-engine",
        tags=["multi-agent", "clinical", "revenue-integrity", "collaboration"],
        steps=[
            WorkflowStep(
                id="extract",
                capability="cdi.extract_concepts",
                input={"text": "$var.clinical_note"},
            ),
            WorkflowStep(
                id="assess",
                capability="revenue_integrity.assess_claim",
                input={"claim_id": "$var.claim_id"},
            ),
            WorkflowStep(
                id="clinical_opinion",
                capability="collaboration.clinical_specialist_opinion",
                input={
                    "clinical_note": "$var.clinical_note",
                    "extracted_concepts": "$steps.extract.concepts",
                },
                depends_on=["extract"],
            ),
            WorkflowStep(
                id="revenue_opinion",
                capability="collaboration.revenue_specialist_opinion",
                input={
                    "claim_id": "$var.claim_id",
                    "revenue_assessment": "$steps.assess.assessment",
                },
                depends_on=["assess"],
            ),
            WorkflowStep(
                id="synthesis",
                capability="collaboration.synthesize_opinions",
                input={
                    "clinical_opinion": "$steps.clinical_opinion.opinion",
                    "revenue_opinion": "$steps.revenue_opinion.opinion",
                },
                depends_on=["clinical_opinion", "revenue_opinion"],
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Case Review — Independent Specialist Opinions & Synthesis",
                    "format": "csv",
                    "columns": ["specialist", "concern_level", "summary"],
                    "data": [
                        {
                            "specialist": "clinical",
                            "concern_level": "$steps.clinical_opinion.opinion.concern_level",
                            "summary": "$steps.clinical_opinion.opinion.summary",
                        },
                        {
                            "specialist": "revenue",
                            "concern_level": "$steps.revenue_opinion.opinion.concern_level",
                            "summary": "$steps.revenue_opinion.opinion.summary",
                        },
                        {
                            "specialist": "combined",
                            "concern_level": "$steps.synthesis.synthesis.overall_concern_level",
                            "summary": "$steps.synthesis.synthesis.combined_summary",
                        },
                    ],
                },
                depends_on=["clinical_opinion", "revenue_opinion", "synthesis"],
            ),
        ],
    )


def _fhir_observation_terminology_lookup() -> WorkflowDefinition:
    """Phase 4 Connectors (FHIR increment): proves the real connection point between the new
    `data.query_fhir` capability and hiva_cdi's already-real terminology data — FHIR
    `Condition`/`Observation` resources carry `code.coding[].system`/`.code`, structurally
    identical to `CodeInfo{system, code, display}` — by chaining a live FHIR query's flattened
    rows (`FhirConnector._flatten_resource`'s `hiva_system`/`code` fields,
    app/tools/connectors/fhir.py) into `cdi.terminology_lookup` via `for_each`, the same
    prior-step-output-as-for_each-source shape `cdi.clinical_note_review` established first.

    A row whose FHIR coding system isn't one hiva_cdi recognizes (`hiva_system` is `None`) fails
    its own for_each row on normal input validation (`TerminologyLookupInput.system` is
    non-empty) — a failed row, not a crashed workflow, same fail-safe shape for_each already
    guarantees everywhere else. Never guesses a system it doesn't recognize."""
    return WorkflowDefinition(
        name="fhir.observation_terminology_lookup",
        version="0.1.0",
        title="Look up real terminology for FHIR resources matching a question",
        description=(
            "Answers a natural-language question against the tenant's FHIR server, then looks up "
            "each returned resource's coded terminology (when its coding system is one hiva_cdi "
            "recognizes — ICD-10-CM/PCS or LOINC) against the real bundled terminology data, and "
            "renders one CSV report of the results."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["fetch", "lookup", "report"],
        owner="hiva-composition-engine",
        tags=["fhir", "connectors", "clinical", "terminology", "for-each"],
        steps=[
            WorkflowStep(
                id="fetch",
                capability="data.query_fhir",
                input={"question": "$var.question"},
            ),
            WorkflowStep(
                id="lookup",
                capability="cdi.terminology_lookup",
                for_each="$steps.fetch.data",
                input={"system": "$item.hiva_system", "code": "$item.code"},
                depends_on=["fetch"],
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "FHIR Resources — Real Terminology Lookups",
                    "format": "csv",
                    "columns": ["item", "output", "error"],
                    "data": "$steps.lookup.items",
                },
                depends_on=["lookup"],
            ),
        ],
    )


def _literature_review() -> WorkflowDefinition:
    """Research Intelligence (PubMed connector increment): chains `cdi.extract_concepts`'s already-
    real clinical entity extraction into the new `research.query_pubmed` external literature
    search — the same prior-step-output-as-for_each-source shape `cdi.clinical_note_review` and
    `fhir.observation_terminology_lookup` already established.

    Honestly documented limitation, not hidden: `for_each` has no per-item conditional filtering (a
    real, already-acknowledged non-goal of the primitive itself — see the for_each docstring's own
    "no per-item field projection" limitation), so this searches literature for every extracted
    concept regardless of its `negated` status. A negated finding ("no evidence of X") still
    generates a literature search on the term "X" itself, not on its negation."""
    return WorkflowDefinition(
        name="cdi.literature_review",
        version="0.1.0",
        title="Extract clinical findings from a note and search literature for each",
        description=(
            "Extracts clinical entities from free text (each with negation/temporality/"
            "attribution status), searches real PubMed literature for each extracted concept, "
            "and renders one CSV report of extracted findings alongside matching articles — "
            "searches on every extracted term regardless of negation status."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["extract", "search", "report"],
        owner="hiva-composition-engine",
        tags=["clinical", "cdi", "research", "pubmed", "for-each"],
        steps=[
            WorkflowStep(
                id="extract",
                capability="cdi.extract_concepts",
                input={"text": "$var.text"},
            ),
            WorkflowStep(
                id="search",
                capability="research.query_pubmed",
                for_each="$steps.extract.concepts",
                input={"question": "$item.text"},
                depends_on=["extract"],
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Literature Review — Extracted Concepts & PubMed Matches",
                    "format": "csv",
                    "columns": ["item", "output", "error"],
                    "data": "$steps.search.items",
                },
                depends_on=["search"],
            ),
        ],
    )


def _audit_review() -> WorkflowDefinition:
    """Compliance Intelligence (audit reporting increment): surfaces this platform's own real,
    already hash-chained `audit_events` history (`app/governance/audit.py`) as a report for the
    first time — `AuditRepository.verify_chain()` already existed and genuinely recomputes/
    verifies tamper-evidence, it was simply never reachable outside a raw DB check before now.

    `report`/`integrity` share a batch (no `depends_on` between them, genuinely independent reads)
    — the same "two independent reads in one batch" shape `collaboration.case_review`'s
    `clinical_opinion`/`revenue_opinion` pairing established, except here both are pure reads with
    no LLM call. `render`'s `data` reads `$steps.report.events` directly (a plain list reference,
    no `for_each` needed) since `compliance.access_report` already returns the whole filtered list
    in one call.

    `required_permissions=["org_admin", "org_viewer"]`, NOT `["org_admin"]` alone — a real
    discrepancy `Planner.plan()`'s own cross-check caught live (`test_workflow_registry.py`):
    `reporting.render`'s `required_roles` is the usual `[org_admin, org_viewer]`, so the workflow-
    level union (which `Planner.plan()` recomputes from every step's own descriptor, not from
    intent) is broader than `compliance.*`'s own org_admin-only stance. This is not a security
    hole: `required_permissions` only gates whether a workflow can be *planned* at all for a given
    caller; each step is still separately authorized at invocation by its own descriptor, so an
    org_viewer caller can start this workflow but gets `PermissionDenied` the moment `report`/
    `integrity` actually run — `compliance.*`'s real access restriction is enforced there, not
    here."""
    return WorkflowDefinition(
        name="compliance.audit_review",
        version="0.1.0",
        title="Report on tenant access history and verify audit chain integrity",
        description=(
            "Reports the tenant's own recent audit trail (actor, action, resource — never the "
            "raw payload details) alongside a real cryptographic verification of the audit "
            "chain's tamper-evidence, rendered as one CSV report."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["report", "integrity", "render"],
        owner="hiva-composition-engine",
        tags=["compliance", "audit", "governance"],
        steps=[
            WorkflowStep(
                id="report",
                capability="compliance.access_report",
                input={
                    "since": "$var.since",
                    "until": "$var.until",
                    "actor_id": "$var.actor_id",
                    "resource_type": "$var.resource_type",
                    "action": "$var.action",
                    "limit": "$var.limit",
                },
            ),
            WorkflowStep(
                id="integrity",
                capability="compliance.verify_audit_integrity",
                input={},
            ),
            WorkflowStep(
                id="render",
                capability="reporting.render",
                input={
                    "title": "Compliance Audit Review",
                    "format": "csv",
                    "columns": ["event_id", "actor_type", "actor_id", "action", "resource_type", "resource_id", "created_at"],
                    "data": "$steps.report.events",
                },
                depends_on=["report", "integrity"],
            ),
        ],
    )


def _compare_corpora() -> WorkflowDefinition:
    """Multi-Connection Querying foundation (layers 1-3): the first workflow whose steps target
    two DIFFERENT connections of the same connector type in one run — proving the mechanism live,
    not just as engine plumbing. Root cause and full design in
    docs — a customer question ("can it answer from 2 unrelated data sources?") led to a live test
    proving this was previously impossible: `ConnectionCredentialResolver.resolve()` always
    resolved a tenant's single DEFAULT `documents` connection regardless of what `connection_id` a
    caller supplied, and `WorkflowStep` had no per-step override at all.

    `corpus_a`/`corpus_b` share a batch (no `depends_on` between them, genuinely independent reads
    against two different document corpora) — same "two independent reads in one batch" shape
    `collaboration.case_review`/`compliance.audit_review` already established. Each step's
    `connection_id` is a `"$var."` reference, not a literal — connection ids are created
    dynamically per tenant, so a workflow definition can never hardcode one; the caller supplies
    which two connections to compare at execution time.

    Deliberately narrow, real scope: this answers "compare these two KNOWN document sets" (the
    caller already knows both connection ids) — NOT "figure out which of my documents mean X",
    which would need the ad hoc plan composer to discover and choose between connections on its
    own. That remains explicitly unbuilt (a separate, harder increment).

    `required_permissions=["org_viewer"]` only — NOT the usual `[org_admin, org_viewer]` pattern
    other workflows here declare. A real discrepancy `Planner.plan()`'s own cross-check caught
    live (same class of bug `compliance.audit_review`'s own docstring already documents hitting):
    `research.query` has `required_roles=[]` (any authenticated tenant member) and
    `reporting.render`'s is `["org_viewer"]` alone here — the union of what THESE THREE STEPS
    specifically require, confirmed by reading the live registry rather than assumed by pattern-
    matching other workflows' declarations."""
    return WorkflowDefinition(
        name="research.compare_corpora",
        version="0.1.0",
        title="Compare an answer to the same question across two document corpora",
        description=(
            "Answers the same question against two different, caller-specified document "
            "connections and renders both answers side by side in one CSV report — for comparing "
            "two known document sets, not for discovering which corpus is relevant."
        ),
        required_permissions=["org_viewer"],
        read_only=True,
        expected_outputs=["corpus_a", "corpus_b", "report"],
        owner="hiva-composition-engine",
        tags=["research", "documents", "multi-connection", "example-workflow"],
        steps=[
            WorkflowStep(
                id="corpus_a",
                capability="research.query",
                input={"question": "$var.question"},
                connection_id="$var.connection_id_a",
            ),
            WorkflowStep(
                id="corpus_b",
                capability="research.query",
                input={"question": "$var.question"},
                connection_id="$var.connection_id_b",
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Corpus Comparison",
                    "format": "csv",
                    "columns": ["corpus", "answer", "confidence"],
                    "data": [
                        {
                            "corpus": "a",
                            "answer": "$steps.corpus_a.answer",
                            "confidence": "$steps.corpus_a.confidence",
                        },
                        {
                            "corpus": "b",
                            "answer": "$steps.corpus_b.answer",
                            "confidence": "$steps.corpus_b.confidence",
                        },
                    ],
                },
                depends_on=["corpus_a", "corpus_b"],
            ),
        ],
    )


def _executive_briefing() -> WorkflowDefinition:
    """Hivadox Insight Engine (Phase 2): the structured-dataset analog of
    `executive.claims_risk_briefing` — `discover` (`data.list_uploads`) replaces
    `claims.list_recent`, a single `for_each` fan-out (`generate_each`) replaces the two-signal
    claims fan-out (there is only one upstream signal here, `insight.generate_findings`, not two),
    `prioritize` merges/ranks exactly the same way, and a new `summarize` step
    (`insight.executive_summary`) narrates the ranked list into an executive-ready summary — the
    Overview/Top Findings/Risks/Recommendations/Expected Impact shape the product spec asked for,
    which claims_risk_briefing's report-only shape doesn't produce.

    `generate_each` varies its target dataset via a payload field (`$item.dataset_id`), not a
    per-step `connection_id` override — see `app/fabric/insight.py`'s module docstring for exactly
    why that distinction is load-bearing here (`for_each` cannot vary `connection_id` per item)."""
    return WorkflowDefinition(
        name="insight.executive_briefing",
        version="0.1.0",
        title="Analyze every uploaded dataset and brief on what matters most",
        description=(
            "Lists the tenant's ready uploaded datasets, generates narrative findings for each "
            "(bounded concurrency, no caller-supplied dataset list needed), ranks all findings by "
            "impact, and synthesizes one executive summary — overview, top findings, risks, "
            "recommendations, and expected impact."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["discover", "generate_each", "prioritize", "summarize", "report"],
        owner="hiva-composition-engine",
        tags=["hivadox", "insight-engine", "for-each", "executive-copilot"],
        steps=[
            WorkflowStep(
                id="discover",
                capability="data.list_uploads",
                input={},
            ),
            WorkflowStep(
                id="generate_each",
                capability="insight.generate_findings",
                for_each="$steps.discover.datasets",
                input={"dataset_id": "$item.dataset_id"},
                depends_on=["discover"],
            ),
            WorkflowStep(
                id="prioritize",
                capability="insight.prioritize_findings",
                input={"dataset_findings": "$steps.generate_each.items"},
                depends_on=["generate_each"],
            ),
            WorkflowStep(
                id="summarize",
                capability="insight.executive_summary",
                input={"ranked_findings": "$steps.prioritize.ranked_findings"},
                depends_on=["prioritize"],
            ),
            WorkflowStep(
                id="report",
                capability="reporting.render",
                input={
                    "title": "Executive Briefing — Ranked Findings",
                    "format": "csv",
                    "columns": [
                        "dataset_id",
                        "display_name",
                        "report_type",
                        "narrative",
                        "impact_score",
                        "confidence",
                        "business_impact",
                    ],
                    "data": "$steps.prioritize.ranked_findings",
                },
                depends_on=["prioritize"],
            ),
        ],
    )


def _period_comparison() -> WorkflowDefinition:
    """Hivadox Trend Analysis (Phase 4): compares two explicitly-chosen datasets (e.g. this
    month's Epic Signal export vs last month's) and narrates what changed, rather than just
    listing both reports side by side. Two independent `insight.generate_findings` calls (not a
    `for_each` — exactly two, caller-chosen datasets, the same "small, explicit set" shape
    `research.compare_corpora` established for documents) feed a new `compare` step
    (`insight.compare_periods`).

    `compare`'s input reads bare `"$steps.period_a"`/`"$steps.period_b"` (the whole step output,
    not a `.field` projection) — correct here because neither `period_a` nor `period_b` is a
    for-each step, so its `CapabilityResult.output` already IS the `GenerateFindingsOutput` shape
    `insight.compare_periods` expects, unlike `executive.claims_risk_briefing`'s `report` step,
    which must read `.items` off an actual for-each aggregate."""
    return WorkflowDefinition(
        name="insight.period_comparison",
        version="0.1.0",
        title="Compare two uploaded datasets representing different periods",
        description=(
            "Generates findings for two specific datasets and narrates what improved, what "
            "declined, and why — e.g. comparing this month's Epic Signal export against last "
            "month's."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["period_a", "period_b", "compare"],
        owner="hiva-composition-engine",
        tags=["hivadox", "insight-engine", "trend-analysis"],
        steps=[
            WorkflowStep(
                id="period_a",
                capability="insight.generate_findings",
                input={"dataset_id": "$var.dataset_id_a"},
            ),
            WorkflowStep(
                id="period_b",
                capability="insight.generate_findings",
                input={"dataset_id": "$var.dataset_id_b"},
            ),
            WorkflowStep(
                id="compare",
                capability="insight.compare_periods",
                input={"findings_a": "$steps.period_a", "findings_b": "$steps.period_b"},
                depends_on=["period_a", "period_b"],
            ),
        ],
    )


def _compare_datasets() -> WorkflowDefinition:
    """Hivadox Multi-File / Cross-Dataset Reasoning (Phase 5): the "documentation up + overtime
    up + revenue down -> one narrative" case from the product spec — correlating DIFFERENT kinds
    of datasets (Epic Signal + HR + Finance), not the SAME kind across time (that's
    `_period_comparison`).

    Deliberately built on `for_each="$var.dataset_ids"` + `input={"dataset_id": "$item"}` — the
    exact precedent `_portfolio_briefing()` already established for a caller-supplied scalar list
    (`for_each="$var.claim_ids"`, `input={"claim_id": "$item"}") — rather than the plan's original
    sketch of fixed named steps (`dataset_a`/`dataset_b`/optional `dataset_c`). This is a real
    improvement found during implementation, not just a stylistic choice: `insight.generate_findings`
    selects its dataset via a plain payload field, not a `connection_id` override (see its own
    module docstring on exactly why), so nothing stops it from running in a for_each — the
    connection_id-per-item limitation that blocked `for_each` elsewhere in this codebase never
    applied here. A for_each over a caller-supplied list naturally supports 2, 3, or more
    datasets — whatever the caller explicitly lists — without a fixed step for each possible count,
    while still only ever touching the caller-chosen datasets (never `data.list_uploads`'
    auto-discovery), preserving the plan's "explicit, user-chosen set, not auto-discovery" scoping."""
    return WorkflowDefinition(
        name="insight.compare_datasets",
        version="0.1.0",
        title="Correlate findings across multiple different uploaded datasets",
        description=(
            "Generates findings for each of a caller-chosen list of datasets (e.g. Epic Signal, "
            "HR, Finance for the same period) and identifies one real, evidence-grounded "
            "cross-dataset correlation connecting them — not separate reports side by side."
        ),
        required_permissions=["org_admin", "org_viewer"],
        read_only=True,
        expected_outputs=["generate_each", "correlate"],
        owner="hiva-composition-engine",
        tags=["hivadox", "insight-engine", "for-each", "cross-dataset-reasoning"],
        steps=[
            WorkflowStep(
                id="generate_each",
                capability="insight.generate_findings",
                for_each="$var.dataset_ids",
                input={"dataset_id": "$item"},
            ),
            WorkflowStep(
                id="correlate",
                capability="insight.correlate_datasets",
                input={"dataset_findings": "$steps.generate_each.items"},
                depends_on=["generate_each"],
            ),
        ],
    )


def build_workflow_registry() -> WorkflowRegistry:
    registry = WorkflowRegistry()
    registry.register(_claim_assessment_and_report())
    registry.register(_knowledge_investigation())
    registry.register(_portfolio_briefing())
    registry.register(_claims_risk_briefing())
    registry.register(_clinical_note_review())
    registry.register(_case_review())
    registry.register(_fhir_observation_terminology_lookup())
    registry.register(_literature_review())
    registry.register(_audit_review())
    registry.register(_compare_corpora())
    registry.register(_executive_briefing())
    registry.register(_period_comparison())
    registry.register(_compare_datasets())
    logger.info("Workflow registry built with %d workflows: %s", len(registry), registry.names())
    return registry


_workflow_registry: WorkflowRegistry | None = None


def get_workflow_registry() -> WorkflowRegistry:
    """Lazy singleton, matching `get_capability_registry()`'s established pattern rather than
    introducing a different lifecycle for the same kind of object."""
    global _workflow_registry
    if _workflow_registry is None:
        _workflow_registry = build_workflow_registry()
    return _workflow_registry
