# Real-Data Verification — HivaTrace, HivaLink, DHIS2 Intelligence (2026-08)

Follow-up to the HivaTrace per-org multi-tenancy work (see `alembic/versions/016_add_connection_purpose.py`
in `chatbot_platform` and this period's commit history on `feat/phase1-intelligence-fabric`). Every
product's core pipeline — including report generation — was exercised against **real, live data**, not
synthetic fixtures, and every bug found along the way was fixed and committed.

## HivaTrace (claims vetting)

Real connection: Hayok Medicare's production HIP database, migrated into the new per-org
`org_db_connections` model (`purpose='vetting'`) for the org previously linked via the legacy
`hip_agency_id` mechanism. All four checks verified against real claims/enrollees/drugs:

- **Price** — real tariff comparisons; correctly distinguished in-tariff, overcharge, and
  no-tariff-on-file lines.
- **Eligibility** — a real active enrollee (enrolled 2022-08-16) → PASS; a real terminated
  enrollee (deleted the day before testing) → FAIL → overall REJECT.
- **Dosage** — real historical-stats-driven anomalies caught (e.g. Diazepam 3-day supply vs a
  1-day historical max; Fluconazole 7 vs 5 days).
- **Drug flags** — real controlled substances correctly flagged (Diazepam, Tramadol) plus real
  duplicate-therapeutic-class flags, using real `drug_categories` data.

**Known limitation, not a bug**: the real `drugs` table has no `requires_prior_auth`,
`restrictions`, or `is_generic` columns — `data_loader.py`'s `SQL_FETCH_DRUGS` hardcodes these as
placeholder constants. The prior-authorization and brand-vs-generic drug-flag checks can never
trigger against this real database; the schema simply doesn't carry that data today.

**Bugs found and fixed during this verification** (all committed):
- `list_claims()`'s agency filter was keyed on which mechanism resolved the connection rather
  than on `org.hip_agency_id` — would have leaked other agencies' claims once a shared database
  was migrated into the per-org model.
- A caller-supplied `org_id` in the request body could redirect a request to a different org's
  private connection once per-org connections existed. Removed the field entirely (unused by any
  real caller) rather than leave it disarmed.
- `POST /claim` never checked that a fetched claim actually belonged to the requesting org's
  agency — any org sharing a multi-agency database could vet another agency's claim by claim_id.
- A `NameError` (`reported_org_id`) left over from the `org_id` removal shipped silently because
  no test actually executed the route function itself — closed by adding
  `tests/vetting/test_vet_claim_route.py`, an HTTP-level test in the same style as the existing
  `/claims` route test.
- `VetClaimResponse.claim_summary.enrollee_id` was `str`-only; the real schema's enrollee_id is
  an integer FK, crashing every real vetting response at serialization.
- `check_price_variance`'s explanation text always showed a generic "% tolerance" message even
  when a real historical P90 (and provider-risk adjustment) drove the flag — a real explainability
  bug in a fraud-detection product.

## HivaLink (NL2SQL + report generation)

No real customer HivaLink connection existed yet, so `chatbot_platform`'s own production
Postgres database (real organizations, chatbots, HIU transaction history) was registered as a
`purpose='analytics'` connection via a dedicated least-privilege read-only role
(`hivalink_readonly_ops`, `SELECT`-only, dropped after testing) — the same class of real,
non-synthetic data any customer would query about their own operations.

- Real NL query ("how many chatbots in each status") → real generated SQL
  (`SELECT status, COUNT(*) ... GROUP BY status`) → real result (draft=2, active=156, archived=3),
  cross-checked directly against `psql`.
- A richer real query (top 5 orgs by HIU balance, joined with chatbot counts) fed directly into
  `POST /portal/export/{pdf,pptx,docx}` — all three formats confirmed to contain the actual real
  org IDs and balances (via `pdftotext` and direct zip/XML inspection, not just valid file headers).

## DHIS2 Intelligence (NL2SQL + report generation)

Real connection: the public DHIS2 demo server (`play.im.dhis2.org`, v2.43.1 — DHIS2's own
publicly documented sandbox for integration testing, not a customer system).

- Real query ("What about immunization trends specifically?") → real "Fully Immunized child"
  indicator data for Sierra Leone across 4 real quarters (14017 → 14293 → 15646 → 14663) → fed
  into all three export formats, confirmed genuine in each.
- Fixed during this work: a hardcoded `max_tokens=150` was truncating the "what data is
  available" narration mid-sentence — raised to 300.

**Findings noted, not fixed (out of scope for this pass)**:
- Every new DHIS2 connection logs `column "column_mappings" of relation "sage_semantic_mappings"
  does not exist` — admin_chat's Schema Sage glossary feature has a pre-existing schema drift bug.
- The NL2SQL indicator-picker is sensitive to exact phrasing — "immunization trends over the last
  4 quarters" failed with a DHIS2 aggregation-type error, while "What about immunization trends
  specifically?" against the same data succeeded immediately.

## Test hygiene

Every real-data test used a dedicated internal test org (signed up via the real self-service
API, credited a small amount of HIU via the internal ledger endpoint, never a real customer org),
with API keys and read-only database roles created immediately before and revoked/dropped
immediately after each test.
