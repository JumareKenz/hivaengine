# SRHR Performance Dashboard — Implementation Plan

**Date:** 2026-06-19  
**Based on:** BACKEND_AUDIT.md findings  
**Target:** ASPIRE-GAC SRHR Performance Dashboard (Bauchi & Sokoto States)  
**Constraint:** Must not interrupt existing flow or cause errors in current operation

---

## Non-Interruption Constraint

Every phase in this plan is designed so that:
1. All existing routes return identical responses at every stage of rollout
2. No existing database table is altered destructively (no renames, drops, type changes)
3. No existing scheduled job is modified or slowed
4. New code is deployed dark (present but inert) before activation
5. Each phase can be independently rolled back by flipping its feature flag off

---

## 3.1 Additive Architecture Principles

These principles govern every phase:

**P1 — New tables only.** No ALTER TABLE on existing tables. If a new feature needs to reference existing data, it reads from existing tables; it does not modify their schema. Exception: adding an optional nullable column to an existing table is permitted only if explicitly called out in the phase description with a list of all known consumers of that table.

**P2 — New routes only.** All new endpoints live under new prefixes (`/api/v1/portal/scoring/`, `/api/v1/portal/forecasting/`, `/api/v1/portal/benchmarking/`, `/api/v1/portal/geospatial/`). Existing route response shapes are never modified. New optional fields may be added to existing responses only if the consuming frontend explicitly opts in (e.g. via query parameter).

**P3 — Independent scheduling.** New scheduled jobs (score recalculation, forecast refresh) run on their own APScheduler jobs with their own cron expressions. They never execute inside an existing job's callback.

**P4 — Call, don't edit.** Reused services (`dhis2_analytics.py`, `dhis2_metadata_cache.py`, `groq_client.py`) are imported and called via their existing public interfaces. If a new parameter is needed, it is added as an optional keyword argument with a default that preserves existing behavior. The existing callers are verified unaffected before merge.

**P5 — Feature-flag gating.** Each new capability gets an environment variable flag (e.g., `SRHR_SCORING_ENABLED`, `SRHR_FORECASTING_ENABLED`). The `require_flag()` pattern from `shared/feature_flags.py` gates all new routes. Flag off = capability fully inert (routes return 404, jobs don't schedule, no DB writes).

**P6 — Follow existing conventions.** New files follow existing naming (snake_case, service singletons via `get_*()` functions). New migrations follow existing Alembic pattern (numbered, raw SQL via `op.execute()` for admin_chat). New config follows existing `AdminSettings` pattern (Pydantic BaseSettings with env vars).

---

## 3.2 Phased Build Sequence

### Phase 1 — Indicator Harmonisation

**What is built:**
- A new configuration file (`services/ai/admin_chat/config/srhr_indicators.yaml`) defining the harmonised SRHR/GARI/national indicator set for Bauchi and Sokoto
- A new service (`services/ai/admin_chat/app/services/srhr_indicator_config.py`) that loads this YAML and provides:
  - `get_indicator_set(connection_id)` → list of indicator UIDs/codes grouped by domain (HMIS, state-priority, GARI programme)
  - `get_indicator_weights()` → weight configuration per indicator for composite index
  - `validate_indicator_availability(connection_id)` → checks which configured indicators actually exist in the DHIS2 metadata cache for a given connection
- A new migration (`009_add_srhr_indicator_sets.py`) creating:
  - `srhr_indicator_sets` table: id, connection_id, name, indicators (JSONB), weights (JSONB), version, is_active, created_at
  - `srhr_indicator_availability` table: id, set_id, indicator_uid, is_available, last_checked_at
- A new API endpoint `GET /api/v1/portal/scoring/indicator-sets/{connection_id}` returning configured indicators and their availability status

**Dependencies from existing codebase:**
- Reads from `dhis2_indicator_cache` table (populated by existing metadata sync)
- Uses existing `get_dhis2_metadata_cache()` singleton for availability checks
- Uses existing Alembic migration infrastructure

**Existing functionality touched:**
- None. Pure addition.

**Testing in isolation:**
- Unit test: load YAML config, verify indicator set structure
- Integration test: given a pre-populated indicator cache, verify `validate_indicator_availability()` correctly identifies present/missing indicators
- Endpoint test: hit the new route, verify JSON response shape

**Regression verification:**
- Run existing endpoint smoke tests (all portal routes)
- Verify metadata cache sync still works (trigger refresh, confirm counts unchanged)

**Rollback:**
- Feature flag `SRHR_SCORING_ENABLED=false` → route returns 404
- Migration can be rolled back (DROP TABLE)

---

### Phase 2 — Statistical Foundation

**What is built:**
- A new utility module (`services/ai/admin_chat/app/services/stats_utils.py`) providing:
  - `compute_mean(values)` → float
  - `compute_stddev(values)` → float
  - `compute_percentiles(values, [25, 50, 75, 90])` → dict
  - `compute_z_score(value, mean, stddev)` → float
  - `detect_trend(time_series)` → {direction, slope, r_squared, change_pct}
  - `simple_forecast(time_series, periods_ahead)` → list of projected values (linear extrapolation)
  - `detect_anomalies_zscore(time_series, threshold=2.5)` → list of anomaly indices
  - `moving_average(time_series, window)` → smoothed series
  - `compute_composite_score(values, weights, normalize_to=100)` → float (0-100)
- No external dependencies beyond Python stdlib (math, statistics) — avoids adding numpy/scipy/statsmodels to requirements unless Phase 5 demands it
- A comprehensive unit test file for this module

**Dependencies from existing codebase:**
- None. Pure utility module with no imports from the application.

**Existing functionality touched:**
- None. Not imported by any existing code until later phases import it.

**Testing in isolation:**
- Pure unit tests with known inputs/outputs
- Edge cases: empty arrays, single-value arrays, all-same values, NaN handling

**Regression verification:**
- No existing code imports this; no regression risk.

**Rollback:**
- Delete the file. No database changes. No flag needed (not exposed via routes).

---

### Phase 3 — Scoring Engine

**What is built:**
- A new service (`services/ai/admin_chat/app/services/srhr_scoring_engine.py`):
  - `calculate_facility_score(connection_id, org_id, facility_uid, period)` → SRHRScore
  - `calculate_batch_scores(connection_id, org_id, org_unit_uids, period)` → list[SRHRScore]
  - Internally: fetches analytics data via existing `Dhis2AnalyticsQuery.query_analytics()`, applies indicator weights from Phase 1 config, computes composite score via Phase 2 `compute_composite_score()`
- Score model: `SRHRScore(org_unit_uid, org_unit_name, level, period, overall_score, domain_scores, indicator_scores, data_completeness_pct, calculated_at)`
- A new migration (`010_add_srhr_scores.py`) creating:
  - `srhr_scores` table: id, connection_id, org_id, org_unit_uid, org_unit_name, level, period, overall_score (NUMERIC(5,2)), domain_scores (JSONB), indicator_scores (JSONB), data_completeness_pct (NUMERIC(5,2)), calculated_at (TIMESTAMPTZ), indicator_set_version
  - Indexes: (connection_id, period, level), (org_unit_uid, period)
- New API endpoints (gated by `SRHR_SCORING_ENABLED`):
  - `POST /api/v1/portal/scoring/calculate` — trigger score calculation for specified org units and period
  - `GET /api/v1/portal/scoring/scores` — retrieve stored scores with filtering (connection_id, period, level, org_unit)
  - `GET /api/v1/portal/scoring/scores/{org_unit_uid}/history` — score time series for a single org unit

**Dependencies from existing codebase:**
- `Dhis2AnalyticsQuery.query_analytics()` — called via existing public interface, no modifications
- `get_dhis2_metadata_cache()` — for org unit name resolution
- Phase 1 `srhr_indicator_config` — for indicator list and weights
- Phase 2 `stats_utils` — for `compute_composite_score()`

**Existing functionality touched:**
- Reads from `Dhis2AnalyticsQuery` via its singleton (`get_dhis2_analytics()`). No edits to this service.
- Reads from metadata cache tables. No edits.

**Testing in isolation:**
- Mock DHIS2 analytics responses → verify score calculation logic
- Verify score persistence to new table
- Verify retrieval endpoints return correct shapes
- Verify missing-data handling (indicator returns no data → score excludes it, reports completeness %)

**Regression verification:**
- Run all existing portal DHIS2 endpoints manually (analytics query, metadata search, NLQ)
- Verify analytics query execution time unchanged (new service makes its own calls, doesn't share connection pool with existing queries)

**Rollback:**
- `SRHR_SCORING_ENABLED=false` → all scoring routes return 404, calculation job doesn't fire
- Score data remains in DB but is inert

---

### Phase 4 — Aggregation & Rollup Layer

**What is built:**
- Extension to the scoring engine (`srhr_scoring_engine.py`):
  - `aggregate_to_lga(connection_id, org_id, period)` — averages facility scores within each LGA
  - `aggregate_to_state(connection_id, org_id, period)` — averages LGA scores within each state
  - `aggregate_cross_state(connection_id, org_id, period)` — national-level summary across states
- Rollup uses org-unit hierarchy from `dhis2_org_unit_cache` (parent_uid → child relationships)
- API endpoints:
  - `GET /api/v1/portal/scoring/rollup/{level}` — scores aggregated at specified level (facility=6, LGA=3, state=2, national=1)
  - `GET /api/v1/portal/scoring/comparison` — side-by-side scores for multiple org units at the same level
- Data shapes designed for three frontend tiers:
  - Governance tier: state/cross-state aggregates with period-over-period change
  - Technical tier: LGA-level scores with indicator breakdown
  - Facility tier: individual facility scores with simplified pass/warning/alert classification

**Dependencies:**
- Phase 3 scoring engine (scores must exist before rollup)
- `dhis2_org_unit_cache` for hierarchy traversal (existing, unmodified)

**Existing functionality touched:**
- Reads org-unit cache via existing queries. No modifications.

**Testing in isolation:**
- Given known facility scores in test DB, verify LGA/state/national aggregation correctness
- Verify hierarchy traversal handles missing parents gracefully
- Verify the three data shapes are distinct and complete

**Regression verification:**
- Existing org-unit search endpoints still work
- Existing analytics queries unaffected

**Rollback:**
- Same flag as Phase 3 (`SRHR_SCORING_ENABLED`). Rollup is inert if scores aren't calculated.

---

### Phase 5 — Forecasting & Anomaly Layer

**What is built:**
- A new service (`services/ai/admin_chat/app/services/srhr_forecasting.py`):
  - `forecast_indicator(connection_id, org_id, indicator_uid, org_unit_uid, periods_ahead=4)` — linear trend extrapolation with confidence interval
  - `detect_service_decline(connection_id, org_id, org_unit_uid)` — identifies indicators with sustained negative trend (≥3 consecutive declining periods)
  - `detect_data_anomalies(connection_id, org_id, org_unit_uid, period)` — z-score based anomaly detection on recent data (supplements DHIS2 native outlier detection with local logic)
  - `generate_alerts(connection_id, org_id)` — produces structured alert objects for declining indicators, anomalies, low completeness
- A new migration (`011_add_srhr_forecasts.py`):
  - `srhr_forecasts` table: id, connection_id, org_unit_uid, indicator_uid, period_generated, forecast_periods (JSONB array), forecast_values (JSONB array), confidence_lower (JSONB), confidence_upper (JSONB), model_type, created_at
  - `srhr_alerts` table: id, connection_id, org_id, org_unit_uid, alert_type (enum: decline/anomaly/completeness/stockout), severity (enum: info/warning/critical), indicator_uid, description, details (JSONB), is_acknowledged, created_at, acknowledged_at
- API endpoints (gated by `SRHR_FORECASTING_ENABLED`):
  - `GET /api/v1/portal/forecasting/predict` — forecast for specified indicator + org unit
  - `GET /api/v1/portal/forecasting/alerts` — active alerts for a connection
  - `POST /api/v1/portal/forecasting/alerts/{id}/acknowledge` — mark alert as seen
  - `GET /api/v1/portal/forecasting/anomalies` — data quality anomalies for a period

**Dependencies:**
- Phase 2 `stats_utils` — trend detection, z-score, simple forecast, moving average
- Existing `Dhis2AnalyticsQuery.query_analytics()` — fetches historical time series
- Existing DHIS2 outlier detection (`detect_outliers()`) — can be called alongside local anomaly detection for comparison

**Existing functionality touched:**
- Calls existing analytics query service (read-only). No modifications.
- May optionally extend `DHIS2IntentClassifier` in `dhis2_intent_router.py` to recognize forecasting-related questions in chat — this would be a backward-compatible addition (new regex patterns in existing lists). Flagged explicitly: the existing `QUALITY_PATTERNS` list in `dhis2_intent_router.py` would gain new entries, but the classifier's output enum already includes `data_quality_check` which covers this. **Low risk, but must be regression-tested.**

**Testing in isolation:**
- Unit tests: given synthetic time series, verify forecast outputs, decline detection, anomaly flagging
- Integration test: mock DHIS2 returning declining data → verify alerts generated
- Verify alert lifecycle (create → list → acknowledge)

**Regression verification:**
- Run NLQ queries through the full pipeline (parse → search → query → narrate)
- Verify intent classification still routes correctly for existing query types
- Verify DHIS2 outlier detection endpoint still works independently

**Rollback:**
- `SRHR_FORECASTING_ENABLED=false` → all forecasting/alert routes return 404, no scheduled forecast generation

---

### Phase 6 — Benchmarking & Ranking

**What is built:**
- A new service (`services/ai/admin_chat/app/services/srhr_benchmarking.py`):
  - `rank_org_units(connection_id, org_id, level, period)` → list ordered by score descending with rank position
  - `compute_percentile_bands(connection_id, org_id, level, period)` → quintile classification (top 20%, above average, average, below average, bottom 20%)
  - `get_peer_comparison(connection_id, org_id, org_unit_uid, period)` → score vs. peer average at same level within same parent
  - `identify_performance_champions(connection_id, org_id, period)` → top N improvers (largest positive score change)
- API endpoints (gated by `SRHR_SCORING_ENABLED` — same flag as scoring, since benchmarking is meaningless without scores):
  - `GET /api/v1/portal/benchmarking/rankings` — ranked list at specified level
  - `GET /api/v1/portal/benchmarking/peer-comparison/{org_unit_uid}` — single unit vs peers
  - `GET /api/v1/portal/benchmarking/champions` — top improvers

**Dependencies:**
- Phase 3/4 scoring engine (scores and rollups must exist)
- Phase 2 `stats_utils.compute_percentiles()`

**Existing functionality touched:**
- None. Pure addition consuming scored data.

**Testing in isolation:**
- Given known scores, verify ranking order, percentile classification, peer comparison math
- Edge cases: ties, single org unit at a level, no historical data for improvement calc

**Regression verification:**
- Existing scoring endpoints still return same data
- No shared state with existing features

**Rollback:**
- Shares flag with scoring. Benchmarking data is derived at query time (no additional stored state beyond scores).

---

### Phase 7 — Geospatial Data Layer

**What is built:**
- A migration (`012_add_geospatial_columns.py`):
  - Adds `latitude DOUBLE PRECISION NULL`, `longitude DOUBLE PRECISION NULL`, `geometry_type VARCHAR(20) NULL` to `dhis2_org_unit_cache`
  - These are nullable additions — existing rows get NULL, existing code that reads the table is unaffected (it uses `SELECT *` via `dict(r)` pattern, extra null columns are harmless)
  - Note: this is the one existing-table modification in the entire plan. Justified because:
    - Columns are nullable (no NOT NULL constraint)
    - No existing code writes to or reads from these columns
    - The existing `_fetch_org_units()` method's DHIS2 API request adds `coordinates` to its fields list — this is a backward-compatible API parameter addition
- Modification to `dhis2_metadata_cache.py` → `_fetch_org_units()`:
  - Add `coordinates` to the DHIS2 API fields parameter: `"fields": "id,code,displayName,shortName,level,parent[id],coordinates,geometry"`
  - Parse coordinates from DHIS2 response (format: `[lng, lat]` for points, GeoJSON for polygons)
  - Store lat/lng in new columns during cache refresh
  - **Backward-compatible**: existing cached data retains NULL coordinates until next refresh; existing queries work unchanged
- New API endpoint (gated by `SRHR_GEOSPATIAL_ENABLED`):
  - `GET /api/v1/portal/geospatial/org-units` — returns org units with coordinates and scores (for heat map rendering)
  - `GET /api/v1/portal/geospatial/boundaries/{org_unit_uid}` — returns coordinate/geometry data for a specific org unit

**Known consumers of `dhis2_org_unit_cache` that must be verified:**
1. `dhis2_nl_query.py` → `_resolve_org_units()` — reads uid, display_name, level. **Unaffected** by new nullable columns.
2. `dhis2_metadata_cache.py` → `get_org_units()` — returns `dict(r)` which will now include lat/lng (null for uncached). **Harmless** — frontend ignores unknown fields.
3. Report builder → org-unit search dropdown. **Unaffected.**

**Dependencies:**
- Existing `dhis2_metadata_cache.py` (modified minimally)
- Phase 3 scores (for heat map score overlay)

**Existing functionality touched:**
- `_fetch_org_units()` in `dhis2_metadata_cache.py`: fields list extended, INSERT statement gains two columns. **Backward-compatible**: same function, same interface, more data cached.
- `dhis2_org_unit_cache` table: two nullable columns added. **Non-destructive.**

**Testing in isolation:**
- Trigger metadata refresh on a connection → verify coordinates populated for org units that have them in DHIS2
- Query geospatial endpoint → verify GeoJSON-compatible output
- Verify org units without coordinates still cache correctly (NULL lat/lng)

**Regression verification:**
- After migration: all existing org-unit queries return same results (with additional null fields)
- NLQ org-unit resolution still works
- Metadata refresh still completes in similar time (small payload increase from coordinates field)

**Rollback:**
- `SRHR_GEOSPATIAL_ENABLED=false` → endpoint returns 404
- Coordinates are cached but unused
- Migration rollback: ALTER TABLE DROP COLUMN (if needed, but nullable columns are harmless to leave)

---

### Phase 8 — Policy-Brief Narrative Generation

**What is built:**
- A new service (`services/ai/admin_chat/app/services/srhr_policy_brief.py`):
  - `generate_policy_brief(connection_id, org_id, org_unit_uid, period)` → structured PolicyBrief object
  - PolicyBrief contains: executive_summary, key_findings (list), performance_assessment, trend_analysis, recommendations (list), data_quality_notes, generated_at
  - Internally: gathers scores (Phase 3), trends (Phase 5), rankings (Phase 6), then constructs a multi-section LLM prompt requesting governance-audience language
  - LLM system prompt designed for: formal tone, actionable recommendations, specific data citations, comparison framing, no technical jargon
  - Max tokens: 2000 (vs 600 for existing narratives) — produces 800-1200 word briefs
- A new report type `policy_brief` added to the report_jobs system:
  - When `report_config.report_type == 'policy_brief'`, the job executor calls `generate_policy_brief()` instead of the standard analytics+narration pipeline
  - PDF generation uses a new template layout (cover page, sections, recommendations box)
  - The existing report_jobs table already has a JSONB `report_config` field — no schema change needed
- API endpoints (gated by `SRHR_POLICY_BRIEF_ENABLED`):
  - `POST /api/v1/portal/reports/policy-brief/generate` — generate and return policy brief content
  - `POST /api/v1/portal/reports/policy-brief/pdf` — generate and return as PDF download

**Dependencies:**
- Phase 3 scoring engine (score data)
- Phase 5 forecasting (trend data, alerts)
- Phase 6 benchmarking (ranking context)
- Existing `groq_client` for LLM generation
- Existing ReportLab PDF infrastructure from `export.py`

**Existing functionality touched:**
- The report_jobs execution path would need a conditional branch for `report_type == 'policy_brief'`. This is within `report_scheduler.py`'s `_execute_job_async()` function.
- **Specific change:** Add an `if report_type == 'policy_brief':` branch in the job executor. Existing report types (`standard`, `analytics`) continue through their existing code path unchanged.
- **Risk mitigation:** The branching happens after job config is loaded — if the report_type is unrecognized, the existing default path runs. The new branch only activates for explicitly-configured `policy_brief` jobs.

**Testing in isolation:**
- Mock score/trend/ranking data → verify policy brief content structure
- Verify PDF generation produces valid PDF with expected sections
- Verify LLM prompt stays within token limits

**Regression verification:**
- Trigger an existing report job → verify it still executes correctly
- Verify existing PDF export endpoint still works
- Verify report_jobs CRUD endpoints still work for existing report types

**Rollback:**
- `SRHR_POLICY_BRIEF_ENABLED=false` → new endpoints return 404
- Existing report jobs continue unchanged (they don't have `report_type: policy_brief`)
- The conditional branch in the executor is harmless when flag is off (the code path is unreachable for existing jobs)

---

### Phase 9 — Hosting & Deployment Architecture (Decision Document Only)

**What is produced:**
A written decision document (not code) covering three options:

**Option A — DHIS2 Custom App Frontend + Existing Backend:**
- Build a DHIS2 App Platform application (React, installed via DHIS2 App Management)
- App authenticates via DHIS2's built-in OAuth2/session tokens
- Backend adds an auth bridge: accepts DHIS2 session tokens, maps DHIS2 user → org/role in HIVA
- Backend remains on current VPS initially; CORS configured for DHIS2 instance origin
- Pros: "within DHIS2" from user perspective; government owns the app installation
- Cons: auth bridge complexity; two systems to maintain; backend still external
- Engineering effort: 2-3 weeks for auth bridge + basic DHIS2 app shell

**Option B — Full Redeployment to Government Infrastructure:**
- Deploy all backend services (Python, PostgreSQL, Redis) onto government-controlled servers
- Requires: server provisioning, dependency installation, TLS certificates, DNS
- Environment variable audit needed: current `/opt/hiva/.env` must be replicated
- Identified hard dependencies: Groq API (external), Qdrant (must be installed), Redis (must be installed), PostgreSQL 15+ (must be installed)
- Local file storage (`/output/`) works on any filesystem
- Pros: full government ownership; data residency guaranteed
- Cons: operational burden on government IT; dependency on government infra team; LLM calls still go external
- Engineering effort: 1-2 weeks for deployment automation; ongoing ops support

**Option C — Hybrid (Recommended for de-risking):**
- Phase 9a (now): build the auth bridge for DHIS2 session token acceptance (low effort, high value regardless of hosting decision)
- Phase 9b (deferred): make hosting decision with ASPIRE-GAC once contract confirms requirements
- Rationale: the auth bridge is needed under both Option A and B; building it early de-risks without committing to a hosting model

**This phase produces NO code changes.** Output is a decision document for stakeholder review.

---

### Phase 10 — Access Control & Audit Logging Hardening

**What is built:**
- Extension to the role model:
  - New roles: `governance_viewer` (aggregate data only, state+ level), `technical_analyst` (LGA+ level, indicator detail), `facility_operator` (own facility only)
  - Implemented as new values in the JWT `org_role` claim
  - Existing roles (`platform_admin`, `org_admin`, `org_viewer`) continue to work unchanged
  - New middleware that maps new roles to allowed aggregation levels:
    - `governance_viewer` → can access state and national endpoints only
    - `technical_analyst` → can access LGA, state, national
    - `facility_operator` → can access only their assigned org unit
- Extension to audit logging:
  - New audit event types for SRHR-specific actions: `SCORE_CALCULATED`, `FORECAST_GENERATED`, `POLICY_BRIEF_GENERATED`, `BENCHMARK_ACCESSED`
  - Logged to existing `query_audit_log` table (admin_chat) using existing append mechanism
- NDPA compliance documentation:
  - Data processing record template
  - Access control matrix document
  - Data residency statement (based on Phase 9 decision)

**Dependencies:**
- Existing JWT authentication infrastructure
- Existing `require_org_member` / `require_org_admin` dependency pattern
- Existing `query_audit_log` table

**Existing functionality touched:**
- Authentication dependencies (`app/api/v1/agency/auth.py`): new role check functions added alongside existing ones. `require_org_member` continues to accept all existing roles. New `require_governance_viewer`, `require_technical_analyst`, `require_facility_operator` dependencies created.
- **Risk:** if the JWT-issuing service (chatbot_platform) doesn't know about new roles, it can't issue them. This requires a coordinated change: chatbot_platform's login endpoint must accept and validate new role assignments.
- **Mitigation:** new roles are backward-compatible — they extend the set, don't replace it. A user with `org_admin` still has full access. New roles are restrictive (less access than existing roles), so they can't accidentally be assigned to break existing users.

**Testing in isolation:**
- Unit test: verify role → allowed-levels mapping
- Integration test: create JWT with `governance_viewer` role → verify state-level endpoint accessible, facility-level endpoint returns 403
- Verify existing `org_admin` JWT still has full access

**Regression verification:**
- Existing users with existing roles → all endpoints work as before
- No login flow changes for existing users

**Rollback:**
- New role checks are additive dependencies on new routes only
- Existing routes use existing auth dependencies (unchanged)
- If new roles cause issues, remove them from JWT issuance — users fall back to existing roles

---

## 3.3 Risk Register

| # | Risk | Likelihood | Impact on Existing Operation | Mitigation |
|---|------|-----------|------------------------------|------------|
| 1 | **LLM cost/latency growth** — policy briefs use 2000 tokens vs 600 for existing narratives; forecasting adds new LLM calls per org unit | Medium | Low (new calls are independent of existing traffic) | Feature-flag gating. Policy briefs generated on-demand or scheduled (not synchronous). Monitor Groq usage dashboard. Set per-org rate limits on new endpoints. Budget: ~$0.01/brief at Groq pricing. |
| 2 | **DHIS2 API rate-limit pressure** — scoring engine queries all indicators for all facilities in batch | High | Medium (could slow existing NLQ queries if DHIS2 rate-limits the shared credential) | Batch scoring runs during off-peak hours (scheduled via APScheduler). Implement DHIS2 request throttling (max N concurrent requests per connection). Cache scores — don't recalculate on every request. Stagger facility-level queries with 100ms delays. |
| 3 | **Schema migration risk** — new tables created alongside existing ones | Low | Low (additive only; no ALTER on existing tables except Phase 7's nullable columns) | All migrations are CREATE TABLE or ADD COLUMN NULL. Tested in dev before production. Alembic downgrade path defined for each migration. |
| 4 | **Quiet coupling** — new code accidentally importing/mutating shared state | Medium | High (could break existing analytics or chat flows) | P4 principle enforced: call, don't edit. Code review checklist item: "does this PR modify any existing service's internal state?" All shared services are singletons — new code gets the same instance but doesn't mutate it. |
| 5 | **Hosting model uncertainty** — building features assuming standalone backend, then ASPIRE-GAC requires DHIS2-native deployment | Medium | Low (most phases are backend logic that works regardless of where it's hosted) | Phase 9 produces decision document early. The auth bridge (Phase 9, Option C) is built regardless. Phases 1-8 produce REST APIs that are hosting-agnostic. Only the auth layer and deployment scripts would change under a different hosting model. Specific assessment: Phases 1-6, 8 are fully portable. Phase 7 (geospatial) is portable. Phase 10 (access control) needs auth bridge from Phase 9 regardless. |
| 6 | **No automated regression tests** — the codebase has effectively zero automated test coverage | High | High (any change could break existing functionality without detection) | Phase 0 (pre-requisite, not in main sequence): establish minimal smoke-test suite covering existing critical paths before any new code is merged. This is explicitly called out as a prerequisite investment, not optional. |
| 7 | **Groq API availability** — single LLM provider for all narrative generation | Medium | Medium (policy briefs fail; existing narratives also fail but have rule-based fallback) | Policy brief generation already has a simpler template-based fallback. Monitor Groq uptime. Consider adding a secondary LLM provider (e.g., re-enable RunPod for fallback) for critical paths. |
| 8 | **Data completeness in Bauchi/Sokoto** — score calculation assumes indicators have data; if DHIS2 has gaps, scores are misleading | High | None (existing operation unaffected; new feature produces incorrect results) | `data_completeness_pct` field on every score. Policy briefs explicitly state completeness. Alerts fire when completeness drops below threshold. Scores not published until minimum completeness (e.g., 60%) is met for an org unit. |
| 9 | **Phase dependency chain** — later phases depend on earlier ones; delay in Phase 3 blocks Phases 4-6, 8 | Medium | None (existing operation unaffected; new features delayed) | Phases 1-2 are independent and can be built in parallel. Phase 7 (geospatial) is independent of Phases 3-6. Phase 9 (decision document) is independent. Phase 10 (access control) depends only on existing auth, not on scoring. Critical path: 1 → 3 → 4 → 6 and 3 → 5 → 8. |
| 10 | **Concurrent metadata refresh conflicts** — scoring engine triggers analytics queries while metadata cache is being refreshed (DELETE + re-INSERT) | Low | Low (scoring query might get empty cache momentarily) | Score calculation checks indicator availability before querying. If cache is empty, defer calculation with retry. The existing cache refresh is transactional (DELETE + INSERT within same connection), but not wrapped in a transaction — this pre-existing design should be noted as technical debt. |

---

## 3.4 Definition of Done

This plan is complete when an engineer can:

1. Read Phase 1 and know exactly:
   - Which files to create (names, locations, purposes)
   - Which existing files to read from (with specific function signatures)
   - Which migration to write and its exact table schema
   - Which feature flag gates the work
   - How to prove they haven't broken metadata sync, NLQ, or existing analytics queries
   - How to roll back if something goes wrong

2. Understand the dependency graph well enough to identify that:
   - Phases 1, 2, 7, 9, and 10 can begin in parallel
   - Phase 3 requires Phases 1 and 2
   - Phase 4 requires Phase 3
   - Phases 5 and 6 require Phase 3
   - Phase 8 requires Phases 3, 5, and 6

3. Know the non-negotiable constraints:
   - Every existing route must return identical responses throughout
   - Every new route is behind a feature flag
   - No existing table schema is destructively modified
   - Every phase has explicit regression verification steps

---

## Pre-Requisite: Phase 0 — Test Safety Net

Before beginning Phase 1, establish:

1. A minimal automated smoke-test suite (`tests/smoke/`) that exercises:
   - Health endpoints (all services)
   - DHIS2 metadata cache refresh (with a test DHIS2 instance or mock)
   - DHIS2 analytics query execution
   - NLQ pipeline (parse → search → query → narrate)
   - Report job CRUD
   - Portal auth (login → JWT → authenticated request)

2. A way to run these tests: `pytest tests/smoke/ -v` with clear pass/fail

3. This suite becomes the gate for every subsequent phase: "run smoke tests before and after merge"

This is a 2-3 day investment that pays for itself immediately by providing the regression safety net the codebase currently lacks entirely.

---

## Dependency Graph (Visual)

```
Phase 0 (Test Safety Net) ←── prerequisite for all
    │
    ├── Phase 1 (Indicator Harmonisation) ──┐
    │                                        │
    ├── Phase 2 (Statistical Foundation) ───┤
    │                                        ▼
    ├── Phase 7 (Geospatial) ────────── Phase 3 (Scoring Engine)
    │                                        │
    ├── Phase 9 (Hosting Decision Doc)       ├──── Phase 4 (Aggregation/Rollup)
    │                                        │         │
    ├── Phase 10 (Access Control)            │         └── Phase 6 (Benchmarking)
    │                                        │                    │
    │                                        └──── Phase 5 (Forecasting)
    │                                                     │
    │                                                     ▼
    │                                              Phase 8 (Policy Brief)
    │                                              [requires 3, 5, 6]
    └──────────────────────────────────────────────────────────────────
```

---

## Estimated Effort (T-Shirt Sizing)

| Phase | Effort | Calendar (1 engineer) | Parallelizable |
|-------|--------|----------------------|----------------|
| 0 — Test Safety Net | S | 2-3 days | Must be first |
| 1 — Indicator Harmonisation | S | 3-4 days | Yes |
| 2 — Statistical Foundation | S | 2-3 days | Yes (parallel with 1) |
| 3 — Scoring Engine | M | 5-7 days | After 1+2 |
| 4 — Aggregation/Rollup | S | 3-4 days | After 3 |
| 5 — Forecasting/Anomaly | M | 5-7 days | After 3 (parallel with 4, 6) |
| 6 — Benchmarking/Ranking | S | 3-4 days | After 3 (parallel with 4, 5) |
| 7 — Geospatial | S | 3-4 days | Independent |
| 8 — Policy Brief | M | 5-7 days | After 3, 5, 6 |
| 9 — Hosting Decision Doc | S | 2-3 days | Independent |
| 10 — Access Control | M | 4-5 days | Independent |

**Total estimated:** ~40-50 engineering days (8-10 weeks with 1 engineer, 4-5 weeks with 2).
