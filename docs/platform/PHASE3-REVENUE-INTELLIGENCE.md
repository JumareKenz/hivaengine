# Phase 3 — Revenue Intelligence

Status: **2 new capabilities shipped** (`claims.prior_authorization_flag`,
`revenue_integrity.portfolio_report`), **4 existing capabilities re-tagged** with honest
marketplace workflow labels, **6 requested workflows explicitly deferred** (documented below,
zero stub code). Written 2026-07-31 in response to an explicit redirect: the roadmap had
previously pointed toward the Data Fabric proposal
([`PHASE3-DATA-FABRIC.md`](PHASE3-DATA-FABRIC.md), still valid, now deprioritized) next; the user
redirected toward operational Revenue Intelligence workflows instead, on the reasoning that real
integrations generate the structured data a Knowledge Graph needs, rather than inventing that data
foundation speculatively first.

The user listed 14 example workflows (Clinical Documentation Improvement, Coding Quality, Charge
Capture, Medical Necessity, Denial Prevention, Prior Authorization, Contract Compliance,
Underpayment Detection, Appeals Intelligence, Payment Variance Analysis, Revenue Leakage
Detection, Case Mix Optimization, Revenue Forecasting, Executive Revenue Command Center) as
illustrative of problems hospitals already budget for. Before writing any code, every one of them
was ground-truthed against what actually exists in this codebase — full-tree searches, direct
reads of `hiva_claims_intelligence`/`hiva_revenue_integrity`, and one Explore pass — per this
platform's standing rule against fake or placeholder implementations (the same discipline
`hiva-cdi` and `hiva-ontology` already established: ship a protocol only when the real shape is
known, defer honestly when it isn't).

## 1. Disposition table

| # | Workflow | Real data? | Disposition |
|---|---|---|---|
| 1 | Underpayment Detection | Yes | Already shipped: `claims.price_integrity.underbilled_lines`/`.underbilled_amount`, `claims.financial_impact.underbilled_exposure`. Re-tagged only (§2). |
| 2 | Contract Compliance | Yes (tariff-based) | Already shipped: `claims.price_integrity`. The tariff comparison is the only real payer-contract-rate proxy in this data — there is no separate payer-contract-terms model. Re-tagged (§2). |
| 3 | Revenue Leakage Detection (per-claim) | Yes | Already shipped: `claims.financial_impact.underbilled_exposure` + `.unvalidatable_amount`. Re-tagged (§2); portfolio-scale version in §3. |
| 4 | Payment Variance Analysis (per-claim) | Yes | Already shipped: `claims.financial_impact`/`claims.price_integrity` line deltas and variance. Re-tagged (§2); portfolio-scale version in §3. |
| 5 | Prior Authorization (flag detection) | Yes, narrow | New: `claims.prior_authorization_flag` (§3). The only real PA data anywhere in this codebase is the `REQUIRES_PRIOR_AUTH` remark code emitted by the drug-flags check — **not** a PA request/response/status tracking system. |
| 6 | Coding Quality | Covered | Already `claims.quality_score` — no new work needed; the name predates this document. |
| 10 | Payment Variance Analysis (portfolio) | Yes | New composite: `revenue_integrity.portfolio_report` (§3). |
| 11 | Revenue Leakage Detection (portfolio) | Yes | Same composite. |
| 14 | Executive Revenue Command Center (v1) | Partial | Same composite, honestly scoped: it reports on a **caller-supplied list of claim IDs**, not an auto-discovered book of business — no upstream route exists to list a tenant's whole claim set. |
| — | CDI | Already shipped, protocol-only (`hiva-cdi`, prior session) | No new work this increment. |
| 7 | Charge Capture | No | Deferred (§4) — needs a charge master / missed-charge feed; zero hits anywhere in the codebase. |
| 8 | Medical Necessity | No | Deferred (§4) — only a free-text reason string exists on one drug-safety finding; no LCD/NCD-style criteria engine anywhere. |
| 9 | Denial Prevention | No | Deferred (§4) — zero denial-reason data; every "denial" hit in the codebase is the unrelated `PermissionDenied` authorization error. |
| 12 | Appeals Intelligence | No | Deferred (§4) — zero appeals data anywhere; confirmed no matches at all, not even a docstring mention. |
| 13 | Case Mix Optimization | No | Deferred (§4) — needs a real DRG grouper; `hiva-cdi` already ships the inert protocol slot for exactly this (its `GrouperService` protocol), so no new package is warranted until a real grouper backend exists. |
| — | Revenue Forecasting (true time-series) | No | Deferred (§4) — no historical time-series surface exists anywhere; `revenue_integrity.portfolio_report` gives a snapshot across claims you name, not a forecast over time. |

## 2. Re-tagged existing capabilities

`claims.price_integrity` and `claims.financial_impact`
(`services/ai/capabilities/hiva_claims_intelligence/src/hiva_claims_intelligence/capabilities.py`)
already compute this money — this increment only adds marketplace-facing workflow tags
(`REVENUE_INTELLIGENCE_WORKFLOW_TAGS`) to their `supported_healthcare_domains`, so a marketplace
browsing by workflow name finds the capability that already does the job, instead of a duplicate
being built under a new name. No logic changed.

| Tag | Backed by |
|---|---|
| `underpayment_detection` | `claims.price_integrity.underbilled_amount`, `claims.financial_impact.impact.underbilled_exposure` |
| `contract_compliance` | `claims.price_integrity` (tariff = the only real contract-rate proxy in this data) |
| `revenue_leakage_detection` | `claims.financial_impact.impact.underbilled_exposure` + `.unvalidatable_amount` |
| `payment_variance_analysis` | `claims.price_integrity` line deltas, `claims.financial_impact.impact.total_adjustment`/`.adjustment_pct` |

## 3. New capabilities

### `claims.prior_authorization_flag`

Package: `hiva_claims_intelligence`. A projection in the same family as `claims.eligibility` and
`claims.drug_safety` — one upstream vetting round-trip restricted to `checks=["drug_flags"]`,
filtered to the `REQUIRES_PRIOR_AUTH` remark code specifically (narrower than
`claims.drug_safety`, which already reports the full restriction-flag set: controlled substances,
high-cost biologics, brand-vs-generic, duplicate drug classes — use that capability for those).

- Output: tri-state `verdict` (`true` = no line requires prior auth, `false` = at least one does,
  `null` = undetermined on a data gap), `lines_requiring_prior_auth`, the raw `findings`.
- Explicitly **not** a prior-authorization request/response/status tracking workflow — there is no
  PA submission, approval, or status data upstream to track. It answers "does this claim need
  prior auth," not "what happened to the prior auth request."

### `revenue_integrity.portfolio_report`

Package: `hiva_revenue_integrity`. A composite-of-composites, following the exact pattern
`revenue_integrity.assess_claim` established (ADR-008): implements zero detection or scoring
logic itself, only invokes other capabilities through the injected `CapabilityInvoker` port.

- Input: `claim_ids` (1–50, caller-supplied — no upstream route exists to auto-discover a
  tenant's whole claim book), `connection_id`, `format` (`pdf`/`pptx`/`csv`), `title`.
- For each claim_id, invokes `revenue_integrity.assess_claim` with bounded concurrency
  (`asyncio.Semaphore`, cap 5) — unlike `assess_claim`'s own fixed 5-way fan-out, this fans out
  over a caller-controlled list, and an unbounded fan-out could open up to 250 simultaneous
  upstream calls for a 50-claim request.
- Aggregates real per-claim numbers already computed by `assess_claim`: total
  overbilled/underbilled/unvalidatable exposure, the distribution of assessment actions
  (REJECT/RECOVER_OVERBILLING/REVIEW/APPROVE), average quality score, count of claims flagged
  `REQUIRES_PRIOR_AUTH`. One row per claim; a claim that fails to assess becomes a failed row, not
  a failed report.
- Renders the aggregate through `reporting.render` (already-shipped capability, unmodified) — no
  new upstream credential plumbing, since `reporting.render`'s own registration already owns its
  `admin_chat_base_url`/bearer-token wiring.
- This is an honest v1 of "Executive Revenue Command Center," "Payment Variance Analysis," and
  "Revenue Leakage Detection" at portfolio scale — scoped explicitly as reporting on the claims
  you give it, not discovering your book of business.

Pure aggregation logic lives in `hiva_revenue_integrity/portfolio.py` (`claim_row`, `summarize`,
`report_rows`), separated from the capability's I/O exactly the way `assessment.py` separates
the consolidation policy from `RevenueIntegrityAssessCapability`.

## 4. Explicitly deferred — no stub code

Per the user's explicit choice (asked directly, since this is a real judgment call): the following
stay **documentation-only**, not protocol-only stubs like `hiva-cdi`/`hiva-ontology`. The
reasoning: CDI's and the ontology package's protocols were shippable because their shape is
industry-standard (terminology systems, DRG groupers, entity resolvers are well-established
concepts) even without a real backend installed yet. None of the six below have that grounding
anywhere in this codebase — inventing a protocol now would risk designing the wrong interface,
the same kind of premature architecture this platform's own review discipline argues against.

| Workflow | What real data source would unblock it |
|---|---|
| Charge Capture | A charge master / missed-charge feed — none connected today. |
| Medical Necessity | An LCD/NCD-style criteria engine — none exists; only a free-text reason string on one drug-safety finding touches this concept at all. |
| Denial Prevention | A payer denial-reason feed — no denial concept exists anywhere (every "denial" hit in the codebase is the fabric's `PermissionDenied` auth error). |
| Appeals Intelligence | An appeals tracking system — zero data of any kind. |
| Case Mix Optimization | A real DRG/MS-DRG grouper — `hiva-cdi`'s `GrouperService` protocol already reserves the slot; install a real grouper via `hiva.cdi.groupers` and this activates with zero core changes. |
| Revenue Forecasting (true time-series) | A historical claims time-series surface — nothing upstream aggregates claims over time today; `revenue_integrity.portfolio_report` gives a snapshot, not a trend. |

## 5. Tests and verification

- `hiva_claims_intelligence`: 3 new tests for `claims.prior_authorization_flag` (detection,
  narrower-than-drug_safety behavior, data-gap undetermined case) — 32/32 package tests pass.
- `hiva_revenue_integrity`: new `tests/test_portfolio.py` (pure aggregation logic) and 6 new
  `PortfolioReportCapability` tests (aggregation, partial-claim-failure survival, render-failure
  propagation, bounded concurrency) — 24/24 package tests pass.
- Orchestrator: `EXPECTED_DOMAIN_BY_NAME` (taxonomy), the exact-pin catalogue test, and the
  generated `docs/platform/capability-graph.md` all updated to include both new capabilities —
  183/183 orchestrator tests pass.
- Real E2E verification against the remote HIP MySQL claim data, using the established
  throwaway-instance-on-a-fresh-port pattern (never the live orchestrator): see
  `hiva_revenue_integrity/scripts/e2e_verify.py`.
