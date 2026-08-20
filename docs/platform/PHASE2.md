# HIVA Phase 2 — Healthcare Intelligence Capabilities

Phase 1/1.5 built the platform: the Intelligence Fabric (`shared/fabric/`), the Capability
Registry, the standard Capability contract, the invocation host, lifecycle management, the event
bus, tracing and the SDK. Phase 2 populates it.

The first principle stands: **HIVA is not a collection of products. Products are compositions of
reusable capabilities.** Phase 2 therefore ships capability *families* — Claims Intelligence,
Revenue Integrity, CDI, Knowledge, Reporting, Universal Query — each as independently versioned,
independently deployable packages that implement the existing contract and register through the
existing registry. Nothing in `shared/fabric/` changes to accommodate them; that is the test that
Phase 1 did its job.

This document is written the way `docs/platform/README.md` is written: it describes what is
actually built, and where something is deliberately not implemented it says so and why. The
repo-root status `.md` files remain unreliable; trust code and tests.

---

## 1. Evidence-based inventory (what Phase 2 reuses)

| Engine | Lives in | State | How Phase 2 uses it |
|---|---|---|---|
| Vetting engine (4 deterministic checks: price, dosage, eligibility, drug flags + historical drug stats + provider risk + LLM recommendation) | `chatbot_platform/app/services/vetting/` | Running at :8400; `POST /api/v1/vetting/claim` supports selective `checks` | Wrapped over HTTP by the `hiva-claims-intelligence` package. **Never re-implemented.** |
| RAG engine (hybrid retrieval: Qdrant + tsrank, HyDE, reranker, confidence scoring) | `chatbot_platform/app/services/rag_engine.py` | Running; already wrapped as `research.query` via the `documents` connector | Generalized into the `knowledge.*` family |
| Universal NL2SQL — powers **HivaLink** (MySQL/Postgres/Mongo, schema resolution, SQL validation, PII scrubbing, narration) | `admin_chat/app/core/universal_nl2sql.py` | Running at :8001; already wrapped as `data.query`; `GET /api/v2/platform/schema` exists | Generalized into the `data.*` / healthcare query family |
| DHIS2 NLQ + metadata cache — **DHIS2 Intelligence** | `admin_chat/app/services/dhis2_*` | Running; wrapped as `data.query_dhis2` | Stays; becomes one source plugin among several |
| Reporting (PDF/Excel generation, Resend email, cron scheduling, visualization) | `admin_chat/app/services/report_scheduler.py`, `email_service.py`, `portal_scheduler.py` | Running; email exposed via `POST /api/v1/portal/notifications/email`; wrapped as the `reporting` connector (approval-gated) | Generalized into the `reporting.*` family |
| Connector framework (auth, health, per-tenant encrypted credentials, plan/execute mutations) | `orchestrator/app/tools/connectors/` | 5 connectors; capability adapter (`ConnectorCapability`) proven | Phase 2F extends the same protocol; **no second connector framework** |
| Fabric host (authorize → lifecycle → validate → audit → execute → audit) | `orchestrator/app/fabric/host.py` | Verified end-to-end | The single invocation path for every Phase 2 capability |

**Constraint discovered during inspection (2026-07-31):** the entire vetting layer in
chatbot_platform (`engine.py`, `data_loader.py`, `checks/*`, `llm.py`, the vetting route) carries
**uncommitted in-flight modifications**. Per this repo's working rule, files with uncommitted work
are not touched. Consequence for Phase 2A: increment 1 wraps the existing HTTP surface only;
upstream additive changes (new checks, a provider-risk route) are deferred until that work is
committed. The disposition table in §4 marks each affected feature.

---

## 2. Capability taxonomy and naming

Names follow the existing dotted convention (`data.query`, `claimify.vet_claim`): the name is the
public contract, never the implementing engine.

| Namespace | Family | Package |
|---|---|---|
| `claims.*` | Claims Intelligence (Phase 2A) | `hiva-claims-intelligence` |
| `revenue_integrity.*` | Revenue Integrity — composite orchestration (Phase 2A+) | `hiva-revenue-integrity` |
| `cdi.*` | Clinical Documentation Intelligence (Phase 2B) | `hiva-cdi` |
| `knowledge.*` | Knowledge Intelligence (Phase 2C) | `hiva-knowledge` |
| `reporting.*` | Reporting & Analytics (Phase 2D) | `hiva-reporting` |
| `data.*` | Universal Healthcare Query (Phase 2E) | orchestrator (existing) + `hiva-data-intelligence` |
| `terminology.*` | Clinical terminology services (shared by CDI/claims) | `hiva-terminology` |

`claimify.vet_claim` is **not** renamed or removed: it keeps serving existing callers
(backward-compatibility requirement). `claims.validate` supersedes it functionally; when the claims
family reaches `stable`, `claimify.vet_claim` gains `deprecated_since`/`replaced_by="claims.validate"`
— the mechanism the descriptor already has for exactly this.

**Revenue Integrity** (added to Phase 2 scope 2026-07-31): positioned as the orchestrating,
buying-center-level family. It implements no detection logic of its own — it *composes*
`claims.*`, `cdi.*`, `reporting.*` and `knowledge.*` through the fabric, which is the first
principle applied to itself. Charge capture, coding quality, medical necessity, prior auth,
contract compliance, payment integrity, denial management, leakage, underpayment recovery, appeals
and case-mix live as capabilities in their owning families; `revenue_integrity.*` capabilities are
declared compositions (`descriptor.dependencies`) over them.

---

## 3. Package architecture

```
services/ai/capabilities/
├── hiva_claims_intelligence/        one installable distribution per family
│   ├── pyproject.toml               own version, own dependencies, entry points
│   ├── src/hiva_claims_intelligence/
│   │   ├── base.py                  upstream HTTP client + error translation (package-local)
│   │   ├── capabilities/            one module per capability
│   │   └── scoring.py               package-owned derived logic (quality score, financial impact)
│   └── tests/                       unit + contract tests, runnable in isolation
├── hiva_revenue_integrity/
├── hiva_knowledge/
└── ...
```

Rules, enforced by construction:

1. **A capability package imports `shared.fabric` (+ pydantic/httpx) and nothing else of HIVA.**
   Never `app.*` of any service, never another capability package. Cross-service function is
   reached over HTTP through the owning service's API — the Claimify precedent.
2. **Capabilities never call each other directly.** A composite declares
   `descriptor.dependencies` and calls them through the host (ADR-006). Because packages cannot
   import the orchestrator, the host is injected: a composite capability's constructor takes a
   `CapabilityInvoker` callable (`(name, payload, ctx) -> CapabilityResult`); the orchestrator
   supplies a closure over its real `CapabilityHost` at registration. Same guarantees as a
   top-level call — authorization, lifecycle, audit, events — no bypass. (ADR-008.)
3. **Two registration paths, chosen by need.** Capabilities with no host-owned dependencies use
   `hiva.capabilities` entry points (pure plugin, zero core edits). Capabilities needing
   host-owned ports (SecretResolver, CapabilityInvoker) are registered in
   `orchestrator/app/fabric/registry.py` with those ports injected — the one edit Phase 1
   documented as acceptable. Both land in the same registry and are indistinguishable to callers.
4. **Versioning:** package version and capability `descriptor.version` move independently;
   registry supports coexisting versions; lifecycle admin can disable/rollback any of them.
5. **Every capability ships:** Pydantic input/output models (JSON Schema and OpenAPI derive from
   them via the existing `/api/v2/capabilities` surface — no hand-written schema), `health()`,
   audit/metrics/tracing via the host (not per-capability code), tests, and a docstring that is
   the documentation of record.

---

## 4. Phase 2A — Claims Intelligence: honest disposition of all 26 requested features

The existing engine's data universe is the HIP claims schema (`claims`, `claims_services`,
`users`, `plans`, `services` tariffs, `drugs`, plus computed drug stats and provider risk
profiles). `claims_services` carries `cost`, `vetted_price` and `verified_price` — submitted vs
vetted vs paid — which makes variance and leakage analytics genuinely computable. What the schema
does **not** carry: CPT/HCPCS/ICD procedure coding, modifiers, prior-auth records, payer
contracts, or clinical documents. Features requiring those are gated on reference data and marked
so — shipping a "detector" with nothing real to detect against is exactly the fake implementation
this platform forbids.

| # | Requested feature | Disposition |
|---|---|---|
| 1 | Claims Validation | **Ships (increment 1)** — `claims.validate`: full deterministic check suite + status, via upstream engine |
| 2 | Overbilling Detection | **Ships (increment 1)** — `claims.price_integrity` classifies positive variance per line (price check) |
| 3 | Underbilling Detection | **Ships (increment 1)** — same capability, negative variance |
| 4 | Eligibility Verification | **Ships (increment 1)** — `claims.eligibility` (eligibility check) |
| 5 | Drug Interaction Validation | **Partial, named honestly** — `claims.drug_safety` = dosage validity + drug restriction flags. True interaction checking needs an interaction knowledge base (RxNorm/DDI); gated on `hiva-terminology` (Phase 2B shared service) |
| 6 | Claims Fraud Detection | **Ships (increment 1)** — the composite signal `claims.validate` already computes (provider risk + stats-informed checks); dedicated `claims.fraud_signals` exposing per-signal breakdown ships when upstream can surface provider risk (see 14) |
| 7 | Duplicate Claim Detection | **Deferred: needs upstream additive check** (new SQL + check module in the vetting engine — blocked only by the uncommitted in-flight vetting work; design in §4.1) |
| 8 | Claims Anomaly Detection | **Ships (increment 1, scoped)** — `claims.anomaly` surfaces the historical-stats outlier findings (z-scores/thresholds the stats loader already computes) present in check details |
| 9 | Claim Quality Scoring | **Ships (increment 1)** — `claims.quality_score`: deterministic, documented scoring over check results (package-owned logic) |
| 10 | Financial Impact Estimation | **Ships (increment 1)** — `claims.financial_impact`: submitted vs recommended totals, per-line deltas, adjustment exposure |
| 11 | Provider Risk Scoring | **Deferred: needs upstream additive route** — risk profile is computed (`stats_loader.load_provider_risk`) but not exposed in the vet response |
| 12 | Provider Behavioral Analytics | **Deferred** — extension of the same stats machinery; same gate as 11 |
| 13 | Denial Prediction | **Ships (increment 2, scoped)** — historical `get_adjustment_probability` + provider risk → calibrated likelihood; LLM narrative optional. Gated with 11 (same upstream surface) |
| 14 | Denial Root Cause Analysis | **Ships (increment 2)** — evidence-grounded LLM analysis over check results (same pattern as the existing `ai_recommendation`, which is real and running) |
| 15 | Appeal Recommendation | **Ships (increment 2)** — same evidence-grounded LLM pattern, provider-side framing |
| 16 | Payment Integrity Analysis | **Ships (increment 2)** — aggregate `cost` vs `vetted_price` vs `verified_price` analysis over a period (real SQL against HIP schema, via upstream analytics route) |
| 17 | Revenue Leakage Detection | **Ships (increment 2)** — Σ(cost − vetted_price) decomposed by provider/service/period; same surface as 16 |
| 18 | Medical Necessity Validation | **Rule-pack gated** — requires coding + clinical criteria (e.g. LCD/NCD-style rules). Plugin interface ships; no fake rules |
| 19 | Coding Validation | **Rule-pack gated** — HIP schema has no CPT/ICD coding on lines |
| 20 | Upcoding Detection | **Rule-pack gated** — same |
| 21 | Unbundling Detection | **Rule-pack gated** — needs NCCI-style edit pairs |
| 22 | Modifier Validation | **Rule-pack gated** — no modifier field exists in the schema |
| 23 | Prior Authorization Validation | **Partial** — `authorization_code` presence/consistency is checkable today (folds into `claims.validate`); real PA validation needs a PA system of record |
| 24 | Contract Compliance Validation | **Rule-pack gated** — no payer-contract data exists |
| 25 | Contract Payment Variance | **Rule-pack gated** — same |
| 26 | Clinical Documentation Validation | **Belongs to CDI** — `cdi.*` (Phase 2B); claims composes it via Revenue Integrity, not by re-implementing it |

“Rule-pack gated” is a designed state, not a shrug: `hiva-claims-intelligence` defines a
`RulePack` plugin protocol (entry-point group `hiva.claims.rulepacks`: rule id, version,
terminology binding, `evaluate(claim_context) -> [Finding]`). A customer or later phase installs a
real NCCI/coding/contract pack and the corresponding capabilities activate; without one they
refuse to pretend, reporting `unavailable: no rule pack installed` in `health()`.

### 4.1 Deferred upstream work (recorded so it isn't lost)

When the in-flight vetting changes land, three additive upstream changes unlock the deferred rows:
1. **Duplicate-claim check**: one SQL (same enrollee ± provider ± service overlap in a window) in
   `data_loader.py` + one check module — the checks framework is already plugin-shaped.
2. **`GET /api/v1/vetting/provider/{id}/risk`**: expose the already-computed risk profile.
3. **Analytics route** for aggregate variance (payment integrity / leakage), reusing
   `claims_services.cost/vetted_price/verified_price`.

---

## 5. Phase 2B — CDI: protocol layer only (evidence-based, 2026-07-31)

Re-inspected before building, the same way as every other family: `grep -rlE
"FHIR|HL7|SNOMED|LOINC|RxNorm|ICD-10|MS-DRG|clinical.?nlp"` across the whole `services/ai` tree
returns exactly two hits, both docstring mentions of future extensibility
(`app/tools/registry.py`, `app/tools/connectors/base.py`) — **zero clinical assets exist
anywhere in this codebase**: no FHIR client, no terminology data, no clinical NLP, no DRG
grouper, no clinical document pipeline. This is a genuinely different starting point from every
other Phase 2 family, which each wrapped a real, running engine. Every general-purpose LLM client
in the repo is also in-flight/uncommitted except one (`admin_chat/app/services/llm_client.py`,
clean) that has no route exposing it generically — using it would mean adding new HTTP surface to
a live service for a speculative feature, not wrapping something that exists, which is a materially
bigger and riskier step than every other Phase 2 increment took.

Phase 2's own instruction for the MS-DRG engine — "Integrate CMS Grouper through an isolated
versioned service. Do NOT implement proprietary DRG logic. Allow replacement by commercial
groupers." — is, read literally, a request for a **protocol**, not content. That instruction
generalizes honestly to the rest of CDI: terminology, clinical NLP, and clinical rules are all
the same shape (a versioned, swappable backend behind a narrow contract) and none of them should
be faked into existence just to have something running.

**What Phase 2B ships**: `hiva-cdi` — five protocols (`TerminologyProvider`, `ClinicalNlpEngine`,
`ClinicalRulePack`, `GrouperService`, plus the `Evidence` data contract every CDI finding must
carry per Phase 2's own requirement: source, confidence, rule triggered, terminology version,
model version). Every protocol ships a `Null*` default that answers honestly ("no backend
installed") rather than silently degrading, matching the fabric's own `NullEventPublisher`/
`NullLifecycleStore` precedent. **Zero CDI capabilities are registered** — following the exact
discipline `hiva-claims-intelligence`'s `RulePack` gating established: a capability that would
have nothing real to say does not exist in the catalogue rather than existing and lying. The
moment a real terminology source, grouper, or clinical NLP library is available (installed as an
entry-point-discovered backend — `hiva.cdi.groupers`, `hiva.cdi.terminology`,
`hiva.cdi.rulepacks`, mirroring claims' `hiva.claims.rulepacks`), the corresponding `cdi.*`
capabilities activate with no core change, per the platform's own plugin-discovery contract.

**Deferred entirely, honestly**: hospital integration connectors (FHIR/HL7v2/CDA — real
connector-framework work once a real or sanctioned test endpoint exists), the clinical data
platform, and every content-bearing module (concept extraction, CC/MCC rules, POA validation,
actual DRG grouping, the query-generation LLM step). None of these are stubbed or half-built;
they simply do not exist yet, and the protocol layer is what a future increment plugs a real
backend into.

### Original design summary (retained for the eventual content-bearing increment)

Modular pipeline, every module its own capability with its own contract; nothing monolithic:

```
hospital integration → clinical data platform → terminology → clinical NLP →
evidence engine → rules engine → MS-DRG service → CDI query engine → financial intelligence
```

- **Hospital integration** = connectors (Phase 2F): FHIR (R4 REST + DocumentReference), HL7 v2
  (MLLP), CDA/CCDA parsing. Each a `Connector` in the existing framework — auth, health,
  metadata, discovery exactly like `dhis2`.
- **Terminology** (`hiva-terminology`, shared with claims): versioned code-system store +
  `terminology.lookup` / `terminology.map` / `terminology.validate_code`. Loads only genuinely
  obtainable distributions (ICD-10-CM/PCS and LOINC are freely distributable; SNOMED CT/UMLS
  require licenses — the loader validates a customer-supplied licensed bundle, it does not bundle
  one). Every response carries the terminology version.
- **Clinical NLP** (`cdi.extract_concepts`): concept extraction with negation
  (NegEx-style), temporality and attribution over clinical text, backed by real libraries —
  evaluated, not hand-waved; confidence on every span.
- **Rules engine** (`cdi.evaluate_rules`): declarative rule packs (CC/MCC detection, POA
  validation, sequencing) versioned like terminology; same RulePack discipline as claims — no
  pack, no pretense.
- **MS-DRG engine** (`cdi.group_drg`): an *isolated, versioned grouper service behind a neutral
  contract* (`GrouperService` protocol: version, group(diagnoses, procedures, demographics) →
  DRG + CC/MCC flags). Integrates the CMS grouper as one implementation; commercial groupers are
  drop-in replacements. **No proprietary DRG logic is implemented in HIVA.**
- **CDI query engine** (`cdi.generate_query`): compliant, non-leading physician clarification
  queries — template-constrained LLM generation with rule/evidence citation, never free-form.
- **Evidence service** (`cdi.evidence`): every CDI recommendation carries source evidence spans,
  confidence, rule id triggered, terminology version, model version, and audit history (the
  fabric's audit chain already records the invocation trail).
- **Financial intelligence** (`cdi.financial_impact`): DRG movement, case-mix delta, estimated
  reimbursement impact, denial risk — computed from grouper output deltas.

Role-specific views (CDI specialist vs coder vs physician) are **capability outputs** (structured
projections), never UI logic in the capability.

---

## 6. Phase 2C — Knowledge Intelligence

Re-inspected 2026-07-31 before building (same discipline as §4): chatbot_platform exposes exactly
one HTTP surface for retrieval — `POST /api/v1/chat/{slug}` (public, slug-scoped, the same route
`research.query`'s `documents` connector already calls). It returns a combined retrieve+generate
result (answer, `confidence_level` ∈ {HIGH,MEDIUM,LOW,NONE}, `confidence_score`, `is_grounded`,
typed `citations` with per-chunk scores, retrieval/generation timing, optional clinical
`AgentBlock`). There is no separate retrieval-only route — `hybrid_retrieve()` is an internal
function in `rag_engine.py`, not an endpoint — and that file currently carries **uncommitted
in-flight work**, so (per this repo's rule) it cannot be touched to add one. The `Document` model
(`app/models/document.py`, itself an uncommitted new file) carries no policy/guideline
classification field, so retrieval cannot honestly be scoped "by document class" today.

Disposition, following the same honesty rule as claims:

| Feature | Disposition |
|---|---|
| RAG question answering with citations/confidence/grounding | **Ships** — `knowledge.answer`, a fully-typed capability over the chat route (the existing `research.query`/`ConnectorCapability` projection drops `is_grounded`, `confidence_level`, and per-citation scores into a generic shape; this exposes the real contract) |
| Semantic/hybrid search (retrieval without generation, ranked chunks) | **Deferred** — needs a retrieval-only route in chatbot_platform; blocked on the uncommitted `rag_engine.py` work landing |
| Cross-document evidence synthesis | **Partial, honestly framed** — hybrid retrieval already draws from the whole corpus and the LLM answer already synthesizes across whatever chunks were retrieved (possibly spanning several documents), so `knowledge.answer` already performs implicit cross-document synthesis. A *named*, explicit multi-document/multi-hop capability is deferred — it needs document-scoped retrieval, which needs the same route as search |
| Citation generation | **Ships** — every `knowledge.answer` result carries typed citations (document_id, filename, chunk_index, content_preview, score) |
| Policy / clinical-guideline retrieval (typed by document class) | **Deferred** — `Document` has no classification field; would need a schema change to a model that's itself mid-flight, or a metadata convention agreed with whoever owns that work |
| Knowledge versioning | **Deferred** — real infrastructure (Qdrant collections/aliases) exists underneath, but nothing above it is exposed at the HTTP boundary this package is allowed to call |
| Multi-turn continuity | **Ships as a side effect** — `knowledge.answer` forwards `conversation_id`; chatbot_platform threads context server-side |

Package: `hiva-knowledge`, capability `knowledge.answer`, wraps the same `documents` connection
(config: `chatbot_slug`, no secret — matching what `research.query` already uses, so a tenant
configured for one is immediately entitled to the other). No retrieval or generation logic is
duplicated; the package only types and passes through what chatbot_platform already returns.

## 7. Phase 2D — Reporting & Analytics

Re-inspected 2026-07-31 against the live admin_chat service (`curl .../openapi.json`) before
building. Real, callable, and safe (no in-flight files touched):

- `POST /api/v1/portal/export/pdf` / `/export/pptx` — take pre-fetched tabular data (title,
  subtitle, ordered columns, row dicts) and stream back a rendered PDF or PPTX. `export.py` is
  untouched by any in-flight work. Auth is `require_org_member` (org_viewer and up) via
  chatbot_platform-issued RS256 JWTs (`org_id`/`org_role` claims) — the **same** token shape
  `shared.auth` already produces, so `CapabilityContext.bearer_token` forwards verbatim with no
  new credential/connection plumbing, exactly the use case its own docstring names
  ("admin_chat's DHIS2 routes are require_org_member-gated, for instance").
- `POST /api/v1/portal/reports/jobs` + `/run` + `GET /runs/{id}/download` — scheduled report jobs
  with async run/download lifecycle. Real and live, but a materially bigger surface (job
  lifecycle, polling, cron scheduling) — scoped to a later increment rather than folded into this
  one under time pressure.
- Approval-gated delivery (email) is **already built** as the orchestrator's `reporting`
  connector (Phase 1) but is deliberately **not** exposed at `/api/v2/capabilities` — mutating,
  approval-gated capabilities fail closed at that surface by design (ADR-005) and are reachable
  only through the conversational governance gate. Phase 2D does not change that; there is
  nothing to add here.

**Ships**: `hiva-reporting`, capability `reporting.render` — `format ∈ {pdf, pptx, csv}` over one
structured payload (title, subtitle, columns, rows). PDF/PPTX delegate to admin_chat's real
renderers (reportlab / python-pptx) via the routes above — no duplicated rendering logic. CSV has
no upstream equivalent anywhere in the codebase (Phase 2's own requirement list asks for it) and
is deterministic stdlib serialization of the same payload shape, so it is implemented directly in
the package (like `hiva-claims-intelligence`'s scoring.py) rather than invented as a fake
upstream wrap. Output is base64-encoded bytes + content-type + filename + size, since
`CapabilityResult.output` is JSON — there is no binary-attachment channel in the fabric today.

**Deferred**: `reporting.schedule` (job lifecycle over report_jobs.py/schedule.py),
`reporting.generate` (NL → data.* query → narrative → render, a declared composition once
`data.*` capabilities and a narrative step exist to compose), Excel (`.xlsx`; admin_chat's own
Excel generator lives in the DHIS2-specific `report_scheduler.py` path, not the generic
export.py — folding it in needs the same generalization admin_chat itself hasn't done yet),
interactive dashboards (no backend today).

## 8. Phase 2E — Universal Healthcare Query

Re-inspected 2026-07-31 before building. What's real today: `universal_sql` (MySQL/PostgreSQL/
MongoDB behind one NL interface, admin_chat's `UniversalNL2SQLEngine`), `dhis2` (DHIS2 analytics
semantics), `documents` (RAG over a document corpus), `rest_api` (NL→endpoint translation,
labelled experimental). The long vendor list in the original brief (Snowflake, BigQuery, Epic,
Cerner, MEDITECH, Oracle Health, …) is a **connector roadmap, not a claim**: none of those
connectors exist in this codebase, and the capability catalogue only ever advertises what's
actually installed (`supported_connector_types` enforces this per-invocation already). Building
one is exactly "write a `Connector`, register it" — no core change — whenever a real or sanctioned
test instance exists to verify against.

**What Phase 2E ships**: "the capability must automatically understand schemas" already has a
real, unified answer sitting unused — every one of the four connectors implements
`fetch_schema() -> SchemaDescriptor` (`app/tools/connectors/base.py`), and none of them expose it
as an invokable capability; only the NL-query path (`data.query` etc.) is wrapped today.
`universal_sql.fetch_schema()` calls the real, live `GET /api/v2/platform/schema` route (tables,
columns, types, primary keys, row estimates — cache-first, backed by `schema_discovery.py`);
`rest_api.fetch_schema()` returns the tenant's actually-registered endpoints; `documents.fetch_schema()`
returns real corpus identity; `dhis2.fetch_schema()` returns the connector's semantic entities
(honestly documented in its own source as not yet live-enumerated). A new `SchemaCapability`
adapter (`orchestrator/app/fabric/schema_capability.py`, sibling to `ConnectorCapability`, built
**in-repo** rather than as a separate package because it wraps in-repo `Connector` instances
directly — matching the platform README's own precedent) exposes these as
`data.schema` / `data.schema_dhis2` / `research.schema` / `data.schema_rest_api`, one per existing
query capability. Zero new upstream calls: this is entirely a case of exposing logic that was
already built and already running, just never given a capability name.

**Deferred, honestly**: semantic query planning above raw schema (needs an LLM-driven planner
that doesn't exist yet), federated multi-source/cross-source joins (needs a query federation
layer — real infrastructure work, not a wrapping exercise), and every vendor connector not listed
above as real.

## 9. Phase 2F — Connectors

One framework (the existing `Connector` protocol + per-tenant encrypted credentials + capability
adapter). Extensions arrive as new connector classes: `fhir` (R4 search + bulk export), `hl7v2`
(MLLP), warehouse dialects via `universal_sql`'s engine support. Streaming/webhook/batch modes
extend the protocol additively when the first connector needs them — not speculatively.

---

## 10. Increment plan

| Increment | Contents | Gate |
|---|---|---|
| 1 (now) | `hiva-claims-intelligence` v0.1: `claims.validate`, `claims.price_integrity`, `claims.eligibility`, `claims.drug_safety`, `claims.anomaly`, `claims.quality_score`, `claims.financial_impact` + RulePack protocol; registered in the orchestrator; E2E-verified | real vet round-trips through the fabric |
| 2 | `revenue_integrity.assess_claim` composite (ADR-008 invoker); denial prediction/root-cause/appeal; payment-integrity + leakage analytics (needs upstream analytics route once vetting work lands) | composite runs through host with declared deps |
| 3 | `knowledge.*` family; `reporting.*` family | wraps verified against live services |
| 4 | `hiva-terminology` + first CDI modules (NLP, rules protocol, grouper contract) | terminology loads real distributions |
| 5 | FHIR/HL7v2 connectors; universal query dialect plugins; federated planning | integration tests vs real endpoints |

Testing philosophy is inherited unchanged: contract tests for every capability (registry
round-trip, schema validation, error taxonomy), integration tests against the real running
services and real Postgres, backward-compatibility tests pinned on `claimify.vet_claim` and the
existing five capabilities' contracts.

---

## 11. Capability domain taxonomy, marketplace metadata, and the dependency graph

Added after the 19-capability increment, before external developers start registering against
this fabric (ADR-009 has the full reasoning; this section is the reference).

### 11.1 Domain taxonomy

`CapabilityDescriptor.domain` (`shared/fabric/contracts/capability.py::CapabilityDomain`) is a
small, closed, additional taxonomy — separate from the pre-existing free-form `category` field,
which stays a per-author namespace tag (`claims`, `data`, `knowledge`, ...). `domain` is what a
catalogue's top-level nav is built from:

| Domain | Members today |
|---|---|
| Revenue Intelligence | `claimify.vet_claim`, all 7 `claims.*`, `revenue_integrity.assess_claim` (9) |
| Data Intelligence | `data.query`, `data.query_dhis2`, `data.query_rest_api`, `data.schema`, `data.schema_dhis2`, `data.schema_rest_api` (6) |
| Knowledge Intelligence | `research.query`, `research.schema`, `knowledge.answer` (3) |
| Reporting & Analytics | `reporting.render` (1) |
| Clinical Intelligence | none — reserved for `hiva-cdi`'s eventual content-bearing capabilities |
| Automation, Communication, Document Intelligence, Security, Infrastructure | none — reserved |

`orchestrator/tests/test_capability_taxonomy.py` enforces this against the live registry: every
served capability must declare a domain, and it must match a pinned expectation table (so a
missed reclassification fails the suite, not just a missing one).

### 11.2 Marketplace metadata

Full field-by-field mapping from the requested marketplace schema to what's actually on
`CapabilityDescriptor` (existing fields kept, nothing duplicated):

| Requested | Field | Notes |
|---|---|---|
| `category` | `domain` (new) + `category` (existing) | see 11.1 |
| `owner` | `owner` | existing, unchanged |
| `tier` | `tier` (new, `MarketplaceTier`) | descriptive only; every capability is `foundation` today — no billing/entitlement system exists |
| `license` | `license` (new) | defaults `"HIVA-Proprietary"` |
| `dependencies` | `dependencies` | existing, unchanged (ADR-006/008) |
| `connectors` | `supported_connector_types` | existing field, pre-dates this request |
| `supported_regions` | `supported_regions` (new) | empty = unrestricted; true for every capability today |
| `supported_healthcare_domains` | `supported_healthcare_domains` (new) | healthcare-business-function tags, e.g. `revenue_cycle_management`; every capability declares these except `reporting.render` (format-agnostic) |
| `requires_phi` | `permissions.requires_phi_access` | existing; not duplicated as a top-level field (see ADR-009) |
| `requires_gpu` | `permissions.requires_gpu` | existing; not duplicated |
| `estimated_cost` | `cost_estimate_usd` | existing field, pre-dates this request |
| `documentation` | `documentation` (new) | repo-relative pointer (a PHASE2.md section today — no per-capability README or hosted docs site exists yet) |

`orchestrator/tests/test_capability_taxonomy.py::test_every_capability_declares_full_marketplace_metadata`
enforces completeness against the live registry.

### 11.3 Capability dependency graph

Generated, not hand-maintained: `orchestrator/app/fabric/graph.py::render_mermaid()` renders the
live registry (domain groupings + real `descriptor.dependencies` edges) as Mermaid;
`scripts/generate_capability_graph.py` writes it to
[`docs/platform/capability-graph.md`](capability-graph.md);
`orchestrator/tests/test_capability_graph.py` fails the suite if that checked-in file drifts from
the registry, or if a rendered edge doesn't correspond to a real, currently-registered
dependency. Today the graph is mostly isolated nodes — `revenue_integrity.assess_claim` is the
only composite, so it's the only capability with any outgoing edges. That's the honest state of
composition-through-the-fabric right now, not a rendering gap.

---

## 12. Beyond Phase 2: the Data Fabric question

Every capability in this document answers a question about one claim, one corpus, or one
connected source, in isolation — nothing today lets a capability recognize that a provider on one
claim is the same provider another system already flagged as high-risk, because there is no
identity that spans systems. Closing that gap (Unified Healthcare Ontology → Entity Resolution →
Patient/Provider/Facility/Terminology Graphs → Knowledge Graph) is real, necessary future work —
written up as a proposal, not started, in
[`docs/platform/PHASE3-DATA-FABRIC.md`](PHASE3-DATA-FABRIC.md), including an evidence-based
accounting of which entities have real, stable identifiers in this codebase today (provider,
barely) versus which don't yet (patient, facility-across-sources, all terminology) and why that
gap — not an implementation gap — is what has to close before any of it can be built honestly.

---

## 13. Phase 3: Revenue Intelligence prioritized ahead of Data Fabric

2026-07-31, same day as §11/§12 above: the user explicitly redirected the roadmap away from Data
Fabric (§12) toward operational Revenue Intelligence workflows — real integrations generating the
structured data a Knowledge Graph would eventually need, rather than building that foundation
speculatively first. §12's Data Fabric proposal remains valid, just deprioritized, not withdrawn.

Full writeup, evidence-based disposition of all 14 requested example workflows, and the two new
capabilities shipped (`claims.prior_authorization_flag`,
`revenue_integrity.portfolio_report`) are in
[`docs/platform/PHASE3-REVENUE-INTELLIGENCE.md`](PHASE3-REVENUE-INTELLIGENCE.md).

## 14. Phase 4: Capability Composition Engine

2026-08-01: a generic execution layer above the Intelligence Fabric — declarative multi-capability
workflows (plan → execute → collect evidence → compose one response) in place of a hand-written
composite class per workflow. Full writeup, architecture, and the two real example workflows are
in [`docs/platform/PHASE4-COMPOSITION-ENGINE.md`](PHASE4-COMPOSITION-ENGINE.md).
