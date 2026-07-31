# ADR-009: A closed top-level domain taxonomy, alongside marketplace metadata

Date: 2026-07-31 · Status: accepted · Phase: 2

## Context

Phase 2 shipped 19 capabilities across six families. `CapabilityDescriptor.category` (ADR-era
Phase 1.5) is deliberately free-form — "constraining it would mean editing the core to introduce
a new kind of capability" — and in practice it's being used as a per-package namespace tag
(`claims`, `data`, `knowledge`, `reporting`, `revenue_integrity`, `research`, `verification`),
not a business-level grouping. With 19 capabilities and more families planned, that namespace-tag
granularity is too fine to browse by, and there is no stable top-level list a catalogue UI or a
new capability author could key off of.

Separately, before external developers start registering capabilities against this fabric, the
descriptor is missing several fields a marketplace needs to filter/display by: packaging tier,
license, region/jurisdiction scope, and a documentation pointer. Some of what was asked for
already exists under different names (`connectors` ≈ `supported_connector_types`, `requires_phi`/
`requires_gpu` ≈ `permissions.requires_phi_access`/`permissions.requires_gpu`, `estimated_cost` ≈
`cost_estimate_usd`, `dependencies` already exists) — the gap is real for the rest.

## Decision

- **New field `domain: CapabilityDomain | None`** — a small, closed enum (10 members:
  Clinical Intelligence, Revenue Intelligence, Knowledge Intelligence, Data Intelligence,
  Reporting & Analytics, Automation, Communication, Document Intelligence, Security,
  Infrastructure), additive alongside `category` rather than replacing it. The two serve
  different, compatible purposes: `domain` is the stable top-level list a marketplace nav is
  built from (growing it is a deliberate, reviewed decision — a new enum member); `category`/
  `tags` stay free-form for per-author fine-grained grouping underneath a domain. `Reporting &
  Analytics` is the one addition beyond the taxonomy request's own example list — nothing else
  fits `reporting.render` without misusing "Document Intelligence" for the opposite direction
  (extracting *from* documents, not producing them).
- `domain` stays `Optional` at the *type* level so the several host-plumbing test fixtures across
  this codebase that build a throwaway `CapabilityDescriptor` (`category="test"` etc., to test
  host/registry/discovery mechanics, not the real catalogue) aren't forced to declare marketplace
  taxonomy. Completeness for the *real* catalogue is enforced instead by
  `orchestrator/tests/test_capability_taxonomy.py`, which walks the live
  `build_capability_registry()` and fails if any served capability has no domain, or a domain
  that doesn't match a pinned expectation table (so a drifted or forgotten reclassification is
  caught, not just an absent one).
- **New fields, all descriptive-only like `cost_estimate_usd`/`permissions.requires_gpu` already
  were** (no billing, entitlement, or region-gating system reads any of them yet):
  `tier: MarketplaceTier` (`foundation`/`premium`/`enterprise`, defaults `foundation` — true of
  every capability today), `license: str` (defaults `"HIVA-Proprietary"`), `supported_regions:
  list[str]` (defaults empty = unrestricted), `supported_healthcare_domains: list[str]`
  (healthcare-business-function tags, e.g. `revenue_cycle_management`; orthogonal to the
  generic, non-healthcare-specific `tags` field), `documentation: str | None` (a repo-relative
  pointer — a PHASE2.md section today, since no per-capability README or hosted docs site
  exists yet; not a URL, because nothing would resolve one).
- **No new field for `requires_phi`/`requires_gpu`/`estimated_cost`/`connectors`.** Duplicating
  `permissions.requires_phi_access` into a second top-level `requires_phi` field was drafted and
  then reverted: it would create two sources of truth that must agree, with a sync invariant to
  enforce and no mechanism yet enforcing it — a duplicated-logic bug waiting to happen, exactly
  what the platform's "no duplicated logic" principle exists to prevent. The existing nested
  fields already answer the marketplace question; this ADR just names the mapping.
- Every one of the 19 real capabilities explicitly declares `domain`, `supported_healthcare_domains`,
  and `documentation` at its registration site (not left to inherit a default, since those three
  genuinely vary per capability). `tier`/`license`/`supported_regions` are left at their contract
  defaults everywhere, since those are uniformly true today — repeating an identical literal at
  19 call sites would be noise, not information.
- **The capability dependency graph is generated, not hand-maintained.**
  `orchestrator/app/fabric/graph.py::render_mermaid()` reads only the registry's public
  `descriptors()` surface (never the private `_dependency_graph()`) and renders one Mermaid
  subgraph per domain with an edge per real `descriptor.dependencies` entry.
  `scripts/generate_capability_graph.py` writes it to `docs/platform/capability-graph.md`;
  `tests/test_capability_graph.py` fails the suite if that checked-in file drifts from what the
  live registry actually produces, and independently asserts every rendered edge corresponds to
  a currently-registered dependency (never fabricated) and that `validate_dependencies()` still
  passes (no cycles).

## Consequences

- A capability catalogue can now group by `domain` for top-level navigation and by `category`/
  `tags`/`supported_healthcare_domains` for finer filtering, without a core edit for the former
  and without constraining the latter.
- The dependency graph stays honest by construction: it is impossible for the checked-in diagram
  to claim a composition relationship that doesn't exist in the registry, because it's rendered
  from the registry, not authored by hand.
- A future capability with a second version, or a future non-`FOUNDATION` tier, is exactly the
  kind of change `test_capability_taxonomy.py`/`test_capability_graph.py` are built to catch
  going stale on — both re-derive from `build_capability_registry()` on every run rather than
  pinning a snapshot that could rot.
