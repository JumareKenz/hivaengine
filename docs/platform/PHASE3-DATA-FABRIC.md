# Phase 3 (proposed) — Unified Healthcare Data Fabric

Status: **§4's minimal increment shipped as a protocol-only package** (`hiva-ontology`,
`ProviderResolver` + `NullProviderResolver`, zero capabilities registered — see §4.1). Everything
else in this document remains a proposal, not started. Written 2026-07-31 in response to a scope
suggestion (verbatim below), after Phase 2's 19 capabilities and taxonomy work landed; the plan
was to make the scope decision explicit before any code is written, the same way every Phase 2
gap was handled (protocol first, defer content until real backing data exists — see PHASE2.md
§5's CDI writeup for the precedent this follows).

> "Right now you have: Capability A, Capability B, Capability C. But not yet: Unified Healthcare
> Ontology → Entity Resolution → Patient Graph → Provider Graph → Facility Graph → Terminology
> Graph → Knowledge Graph. Without this, cross-capability reasoning will eventually plateau."

The underlying claim is correct and worth taking seriously: every Phase 2 capability answers a
question about *one* claim, *one* corpus, *one* connected source, in isolation. Nothing today
lets a capability ask "is the provider on this claim the same provider this other system flagged
as high-risk," because there is no notion of "provider" that spans systems — only whatever ID the
system it's currently talking to happens to use.

## 1. What's real today (evidence, not aspiration)

The same discipline as PHASE2.md §1 — reuse what exists, state plainly what doesn't:

| Entity notion | Where it's real | Shape | Cross-source? |
|---|---|---|---|
| Provider | `chatbot_platform`'s HIP MySQL `claims.provider_id` | Stable integer, internal to one MySQL DB (`stats_loader.py`, provider-risk lookups) | No — never joined against any other system's provider identity |
| Enrollee/patient | Same MySQL DB, `claims.client_name` aliased `enrollee_id` | **A name string, not a stable ID** — collides across real people, not usable as an entity key | No |
| Facility | A *different* connected source's `consultation_logs`/`facility_id` (`admin_chat/app/services/clinical_reporting.py`) | Stable integer, scoped to that source only | No — unrelated to the claims provider_id above; different tenant, different schema, never connected to each other |
| Terminology (ICD-10/SNOMED/LOINC/RxNorm) | Nowhere | — | Confirmed absent platform-wide in Phase 2B's CDI reconnaissance (PHASE2.md §5) |
| Knowledge graph | Nowhere | — | `knowledge.answer`/`research.query` do vector retrieval (Qdrant), not graph reasoning |

Two consequences fall directly out of this table:

1. **"Entity resolution" has nothing to resolve yet.** Resolution means recognizing the same
   real-world provider/patient/facility across two or more sources that each have their own
   identifier for it. Today's connected sources don't overlap — the claims MySQL DB's
   `provider_id` and the reporting Postgres DB's `facility_id` describe different tenants
   entirely. Building resolution logic now would mean writing matching code with no real pairs to
   validate it against — the exact "no fake implementations" trap CDI's terminology/NLP/grouper
   layer deliberately avoided (PHASE2.md §5) by shipping protocols instead of content.
2. **A "Patient Graph" has no patient identity to build on.** The one field that names a patient
   is a free-text name, not an ID. Any patient-graph node built today would be keyed on something
   that isn't actually stable identity — worse than not building it, because it would *look*
   authoritative while being wrong the first time two enrollees share a name.

Provider identity is the one place real, stable, structured data exists today. Everything else in
the requested stack (Patient Graph, Facility Graph, Terminology Graph, Knowledge Graph,
cross-source Entity Resolution) is genuinely future work gated on data that doesn't exist in this
codebase yet — not a Phase 3 implementation gap, a Phase 3 *data* gap.

## 2. Proposed layering (for when the data exists)

Kept in the user's own order, since it's the right dependency order regardless of when each layer
starts:

```
Unified Healthcare Ontology
        ↓
Entity Resolution
        ↓
Patient Graph · Provider Graph · Facility Graph · Terminology Graph
        ↓
Knowledge Graph (cross-capability reasoning over all of the above)
```

- **Unified Healthcare Ontology** — a shared vocabulary for "provider," "patient," "facility,"
  "claim," "encounter" that every capability's typed models already implicitly assume but never
  declare centrally. This is the one layer that's pure design work, not data-gated — it could
  start now as a shared Pydantic/JSON-Schema vocabulary in `shared/fabric/`, the same place the
  `Capability` contract itself lives.
- **Entity Resolution** — a `shared.fabric.ports`-style protocol (mirroring `SecretResolver`,
  `CapabilityInvoker`) that takes a source-scoped identifier and returns a resolved ontology
  entity or "unresolved." Ships with a `NullEntityResolver` (always "unresolved," honestly) until
  a real matching implementation exists — the identical pattern CDI's `NullTerminologyProvider`
  established.
- **Patient / Provider / Facility / Terminology Graphs** — each is a `GraphProvider`-shaped port
  a capability queries by resolved entity ID. Provider is the one with real data to start from
  (§1); the other three stay protocol-only exactly like CDI's four modules, activated by
  installing a real backend via an entry-point group (`hiva.graph.providers`, mirroring
  `hiva.cdi.terminology`) — zero core changes needed when that day comes.
- **Knowledge Graph** — the capstone: cross-capability reasoning over resolved entities plus the
  terminology/knowledge layers. This is the layer that actually answers "is this the same
  high-risk provider," and it cannot be honestly built before the layers under it exist for real.

## 3. What would NOT be honest to build right now

Consistent with every other deferred item in PHASE2.md: a Patient Graph, Facility Graph, or
Terminology Graph shipped today would have zero real backing data and would either (a) return
fabricated relationships, or (b) be a Null stub with no capability ever exercising it — indistinguishable
from not existing, but adding surface area, docs, and maintenance burden for nothing. Same
verdict as CDI's terminology/NLP/grouper layer in Phase 2B.

## 4. Recommended honest first increment — shipped, but not the way this section originally assumed

Scoped to what §1 shows is actually real: a `ProviderIdentity` protocol in a new `hiva-ontology`
package —

- One ontology type: `ResolvedProvider` (ontology id, source system, source-scoped id, display
  name, optional NPI). Shipped as written, in `hiva_ontology/entities.py`.
- One protocol: `ProviderResolver`, `async resolve(*, source: str, source_provider_id: str) ->
  ResolvedProvider | None`. Shipped as written, in `hiva_ontology/resolver.py`, discovered via a
  new `hiva.ontology.provider_resolvers` entry-point group — mirroring `hiva_cdi.grouper`'s
  `resolve_grouper()` pattern exactly.

**What this section got wrong, corrected before writing code**: it assumed "one real
implementation: wraps the existing HIP MySQL `provider_id` lookup already used by
`stats_loader.py`" would need zero new upstream calls, the same way Phase 2E's schema family did.
That assumption didn't hold. Checking `chatbot_platform/app/services/vetting/engine.py`'s actual
response assembly (the `response = {...}` dict at the end of `execute()`) shows `provider_id` and
`provider_risk` are fetched and used internally (feeding `_determine_overall_status` and the
severity adjustment in checks) but **never included in the HTTP response** — only `claim_id`,
`org_id`, `vetting_status`, `checks`, `claim_summary`, `ai_recommendation`, `metadata` are
returned. `claim_summary` itself doesn't carry `provider_id` either. So there is no existing HTTP
surface to wrap without adding fields to that response — and the entire vetting layer
(`engine.py`, `data_loader.py`, `vetting.py`, `stats_loader.py`) carries the same pre-existing
uncommitted in-flight modifications recorded in PHASE2.md §1.

Given the choice — get an explicit narrow exception to touch the in-flight response (the same
kind of exception granted for the JWT timezone fix) versus ship protocol-only like CDI — the user
chose **protocol-only**. So `hiva-ontology` shipped with the identical disposition as
`hiva-cdi`: `NullProviderResolver` is the only implementation, zero capabilities registered,
proven inert by `orchestrator/tests/test_ontology_package_is_inert.py`. No graph database, no
real resolver — this increment is purely the extension point, exactly as small as originally
intended, just without the one piece of real backing data this section assumed would be free to
reach.

### 4.1 What activates this for real

Either of two triggers, whichever comes first:

1. The vetting layer's in-flight work lands (commits, no more uncommitted diff) and
   `provider_id`/`provider_risk` get added to the response `dict` in `engine.py` through the
   normal edit process — at which point a real `ProviderResolver` implementation can wrap that
   route the same way `hiva-claims-intelligence` wraps `/api/v1/vetting/claim` today.
2. The user grants the same kind of narrow, explicit exception given for the JWT fix: add exactly
   those two keys to the in-flight response dict, touching nothing else in that file.

Either way, zero core changes are needed elsewhere — installing the real implementation via the
`hiva.ontology.provider_resolvers` entry point is the whole activation, matching every other
protocol-first layer in this platform (CDI's four modules, claims' `RulePack`).

## 5. Open decisions

1. ~~Does Entity Resolution/the ontology live in `shared/fabric/` or as its own capability
   package?~~ **Decided**: `hiva-ontology` is its own capability package
   (`services/ai/capabilities/hiva_ontology/`), mirroring `hiva-cdi` — the same reasoning applies
   (domain-specific content, not a generic fabric primitive like `Capability`/`CapabilityContext`
   itself).
2. ~~Is the recommended first increment the right scope?~~ **Decided, then corrected**: shipped
   as protocol-only (§4), not provider-data-backed as originally assumed — see §4's corrected
   writeup for why.
3. Still open: is it worth granting the narrow exception (§4.1, option 2) to unblock a *real*
   `ProviderResolver` now, rather than waiting for the vetting layer's in-flight work to land on
   its own schedule? Not decided by this document.
4. Graph storage technology, if/when a real graph is warranted, remains unscoped on purpose —
   picking one before there's real multi-source data to store would be speculative infrastructure
   choice, the same category of premature decision this document argues against making for the
   graphs themselves.
