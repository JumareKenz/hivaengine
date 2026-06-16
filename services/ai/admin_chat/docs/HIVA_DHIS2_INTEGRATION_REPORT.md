# Professional Recommendation: DHIS2 Web API Integration

> **Date**: 2026-05-05
> **Context**: DHIS2 Plugin Portal for Health Data Integration
> **Scope**: How to connect to DHIS2 instances to exchange health data (any program)

---

## Executive Summary

DHIS2 is used worldwide for **all health programs**: HIV/AIDS, TB, Malaria, Immunization, Maternal & Child Health, Nutrition, Disease Surveillance, and more.

This portal is **program-agnostic** - it works with **any** data configured in DHIS2, not just HIV.

DHIS2 exposes a comprehensive **REST Web API** (`/api`) that is the canonical integration surface for all external systems. The portal can **consume aggregated data** from any DHIS2 program and potentially **push computed indicators** back. The Web API is the correct and only supported integration path.

**Bottom line**: Use the DHIS2 Web API over HTTPS with **Basic Authentication** (username/password), encrypt credentials at rest using the existing `CredentialCrypto` infrastructure, target the **Analytics API** (`/api/analytics`) for reading aggregated data, and the **Data Value Sets API** (`/api/dataValueSets`) for writing data back. Cache metadata aggressively, use `CODE` identifier schemes for cross-system stability, and implement exponential-backoff retry logic.

---

## 1. Why the Web API (and Not Direct Database or FHIR)

| Approach | Feasibility | Recommendation |
|----------|-------------|--------------|
| **Web API** | Official, stable, versioned (28–43), fully documented | **Primary and recommended** |
| Direct DB connection | Requires Postgres access; breaks with every DHIS2 upgrade | Not recommended; violates abstraction |
| FHIR | DHIS2 has experimental FHIR support but it is limited to tracker data and not suitable for aggregate analytics | Not recommended for HIVA's reporting use case |
| ADX (IHE QRPH) | Standardized XML format for aggregate data exchange; supported but verbose | Useful for bulk cross-country exchange; overkill for HIVA's scoped queries |

The DHIS2 Web API follows REST principles: resources are identified by URI, representations are available in JSON/XML/CSV, and HTTP verbs (GET/POST/PUT/DELETE/PATCH) determine the operation.

---

## 2. Authentication: The Options

DHIS2 supports three authentication protocols for API access:

### 2.1 Personal Access Tokens (PAT) — DHIS2 Recommended
- **How**: `Authorization: ApiToken d2pat_...`
- **Pros**: Token can be scoped (IP allowlist, HTTP method restrictions, expiry), does not expose user password, revocable independently.
- **Cons**: Requires DHIS2 v2.38.1+ on the target instance; token must be generated through UI or API first; not all production HMIS instances have this enabled.
- **Verdict**: Best practice for greenfield integrations, but **not used in HIVA per product decision**.

### 2.2 OAuth 2.0
- **How**: Authorization-code or password grant flow; bearer token in `Authorization: Bearer ...`.
- **Pros**: Industry standard; no password in every request; refresh tokens available.
- **Cons**: Requires browser redirect for auth-code grant (not suitable for server-to-server); password grant is functionally similar to Basic Auth but with extra complexity; requires client registration in DHIS2.
- **Verdict**: Overkill for server-side report generation; suitable only if HIVA exposes a user-facing OAuth login to DHIS2.

### 2.3 Basic Authentication — HIVA's Chosen Path
- **How**: `Authorization: Basic base64(username:password)`
- **Pros**: Universally supported (all DHIS2 versions); zero setup on the DHIS2 side beyond creating a user.
- **Cons**: Password sent in every request; must be paired with **HTTPS** (hard requirement); if password changes, integration breaks.
- **Mitigation**: Store credentials encrypted at rest (already implemented via `CredentialCrypto` + Fernet); use a **dedicated read-only service account** with minimal authorities (`F_ANALYTICS_API_READ`, org-unit scoped); never store in plaintext.
- **Verdict**: **Selected for HIVA** given the need for broad compatibility with older DHIS2 instances deployed in ministries of health.

**Implementation note**: The existing `portal/connections.py` already encrypts `username` and `password` using Fernet and stores them in `dhis2_connections.username_encrypted / password_encrypted`. This aligns with the mitigation strategy above.

---

## 3. Reading Data: The Analytics API

For HIVA's reporting, scheduling, and export features, the **Analytics API** is the correct endpoint:

```
GET /api/analytics?dimension=dx:<data-element-or-indicator-ids>&dimension=pe:<periods>&dimension=ou:<org-units>&filter=...
```

### Why Analytics (not raw Data Value Sets)?

| Feature | Analytics API | Data Value Sets API |
|---------|-------------|---------------------|
| Aggregation | Automatic (SUM, AVERAGE, etc.) | Raw values only |
| Indicators | Supports indicator formulas | Only data elements |
| Relative periods | `LAST_12_MONTHS`, `THIS_QUARTER`, etc. | Fixed periods only |
| Org-unit hierarchy | Aggregates children automatically | Explicit org units only |
| Performance | Pre-aggregated analytics tables | Queries transactional table |

HIVA needs aggregated KPIs (cases, deaths, coverage rates, testing volumes). Analytics provides this out-of-the-box.

### Key Query Parameters for HIVA

| Parameter | Purpose | Example |
|-----------|---------|---------|
| `dimension=dx:...` | Select data elements, indicators, program indicators | `dimension=dx:DE_GROUP-<hiv_de_group_id>` |
| `dimension=pe:...` | Select periods | `dimension=pe:LAST_6_MONTHS` |
| `dimension=ou:...` | Select organisation units | `dimension=ou:USER_ORGUNIT;LEVEL-3` |
| `filter=...` | Filter without including dimension in output | `filter=pe:2024Q1;2024Q2` |
| `aggregationType` | Override default aggregation | `aggregationType=SUM` |
| `skipMeta=true` | Exclude metadata (faster if cached locally) | `skipMeta=true` |
| `outputIdScheme=CODE` | Return codes instead of UIDs | `outputIdScheme=CODE` |
| `includeNumDen=true` | Include numerator/denominator for indicators | `includeNumDen=true` |

### Recommended HIVA Pattern

1. **Cache metadata** (`/api/dataElements`, `/api/indicators`, `/api/organisationUnits`) locally in the portal DB or Redis; refresh daily.
2. **Use `CODE` id scheme** for all metadata references in stored configurations. Codes survive UID changes during metadata import/export cycles.
3. **Query analytics with `skipMeta=true`** after local metadata cache is warm; this reduces payload by ~60%.
4. **Use relative periods** (`LAST_12_MONTHS`, `THIS_YEAR`) in stored schedule configurations so reports are dynamic.

### Example: HIV Testing & Treatment Indicators

```http
GET /api/analytics.json
  ?dimension=dx:HTS_TST_POS;TX_CURR;TX_NEW;PMTCT_STAT_POS
  &dimension=pe:LAST_4_QUARTERS
  &dimension=ou:USER_ORGUNIT
  &outputIdScheme=CODE
  &skipMeta=true
Authorization: Basic <base64(user:pass)>
```

*(Replace indicator UIDs with the actual UIDs from the DHIS2 HIV metadata package installed on the target instance.)*

---

## 4. Writing Data: Data Value Sets API

If HIVA computes supplemental indicators (e.g., AI-modeled forecasting, custom risk scores) and needs to push them back to DHIS2:

```
POST /api/dataValueSets
Content-Type: application/json
```

```json
{
  "dataValues": [
    {
      "dataElement": "HIVA_FORECAST_01",
      "period": "202604",
      "orgUnit": "OU_123456",
      "value": "147",
      "comment": "Generated by HIVA Agent v2"
    }
  ]
}
```

### Best Practices for Write Operations
- Use `dryRun=true` first to validate without persisting.
- Set `importStrategy=CREATE_AND_UPDATE` to allow idempotent writes.
- Use `idScheme=CODE` if the target data elements have stable codes.
- Include a `comment` or `attributeOptionCombo` to tag HIVA-sourced data for audit.

---

## 5. Tracker Data: When HIVA Needs Individual-Level Data

If HIVA eventually needs to query or update individual patient records (e.g., for case-based surveillance or longitudinal care tracking):

- **Read**: `GET /api/tracker/trackedEntities?program=<hiv_program_id>&orgUnit=...`
- **Write**: `POST /api/tracker` (async recommended for bulk)

**Important**: DHIS2 deprecated the old tracker endpoints (`/api/trackedEntityInstance`) in version 42. HIVA should use the new `/api/tracker` endpoints exclusively.

**Recommendation**: For the current HIVA plugin scope (aggregate reporting, PDF/PPTX export, scheduling), **tracker API is not required**. Stick to Analytics + Data Value Sets until a case-based use case is explicitly defined.

---

## 6. Metadata Management & Identifier Schemes

### 6.1 Why `CODE` is Better Than `UID` for Integration

- **UIDs** are auto-generated and change when metadata is exported/imported across instances.
- **CODEs** are human-assigned, stable, and explicitly recommended by DHIS2 for interoperability.
- The WHO DHIS2 HIV metadata package assigns standard codes to all core indicators and data elements.

**HIVA implementation**: Store `dhis2_data_element_code` and `dhis2_indicator_code` in the `kpis` JSONB column of `hiva_schedules`, not UIDs. At query time, resolve CODE→UID via a local cache or pass `inputIdScheme=CODE` directly to DHIS2 (supported since v2.30).

### 6.2 Metadata Cache Strategy

| Resource | Endpoint | Cache TTL | Purpose |
|----------|----------|-----------|---------|
| Data Elements | `/api/dataElements?fields=id,code,name,shortName` | 24h | KPI mapping |
| Indicators | `/api/indicators?fields=id,code,name,numerator,denominator` | 24h | Report definitions |
| Org Units | `/api/organisationUnits?fields=id,code,name,level,parent` | 24h | Hierarchy navigation |
| Category Combos | `/api/categoryCombos?fields=id,code,name` | 24h | Disaggregation handling |

Cache invalidation should be triggered by a background job or manual "Refresh Metadata" button in the portal UI.

---

## 7. Connection & Resilience Patterns

### 7.1 HTTP Client Configuration

- **Async client**: `httpx.AsyncClient` with `limits=Limits(max_connections=20, max_keepalive_connections=10)`.
- **Timeouts**: 30s connect, 120s read (analytics queries on large hierarchies can be slow).
- **Retry logic**: Exponential backoff (1s, 2s, 4s, 8s) on `httpx.NetworkError`, `httpx.TimeoutException`, and HTTP 502/503/504. Do not retry on 401/403/404.

### 7.2 Rate Limiting & Concurrency

- DHIS2 analytics queries are CPU/memory-intensive. Do not run more than **2–3 concurrent analytics requests** against a single DHIS2 instance.
- Apply the existing portal rate limit (500 req/hour) specifically to DHIS2-originating requests.
- For scheduled reports, stagger cron triggers across the hour to avoid thundering herd.

### 7.3 Health Check / Connection Test

The existing `/api/v1/portal/connection/dhis2/{id}/test` endpoint should call:

```http
GET /api/system/info
Authorization: Basic <cred>
```

This endpoint is lightweight and returns the DHIS2 version, confirming both connectivity and authentication validity.

---

## 8. Security Checklist

| Control | Status | Implementation |
|---------|--------|----------------|
| HTTPS only | Required | Reject HTTP URLs in connection creation |
| Credentials encrypted at rest | Implemented | `CredentialCrypto.encrypt()` in `connections.py` |
| Service account with minimal privileges | Required | Recommend `F_ANALYTICS_API_READ`, scoped org units |
| No PAT usage | Decided | Not used per product decision |
| Connection timeout | Required | 30s connect / 120s read |
| Retry with backoff | Required | Exponential, max 3 retries |
| Request logging (no credential logging) | Required | Log URL + response code, never log `Authorization` header |
| Rate limiting | Required | 500 req/hour per connection |

---

## 9. WHO/DHIS2 Health Data Toolkit Support

The WHO DHIS2 Health Data Toolkit provides **standard metadata packages** for multiple health programs:

- **HIV** - HTS_TST, TX_CURR, PMTCT_STAT, etc.
- **TB** - TB cases, treatment outcomes, DR-TB
- **Malaria** - Test positivity, cases, bed net distribution
- **Immunization** - Coverage, dropout rates, VPD cases
- **Maternal & Child Health** - ANC, delivery, PNC coverage
- **Nutrition** - GAM rates, supplementation
- And more programs...

**Recommendation**: When onboarding a new DHIS2 connection:
1. The metadata cache automatically fetches ALL indicators/data elements from the instance
2. Users can search/filter using the dropdowns to find any program data
3. Natural language queries work with any data available in DHIS2
4. No hardcoded program-specific logic - works with any DHIS2 configuration

This ensures the portal works seamlessly with **any DHIS2 instance** - whether it uses WHO standard packages or custom national configurations.

---

## 10. Implementation Roadmap

| Phase | Task | Endpoint / File |
|-------|------|-----------------|
| 1 | Connection CRUD + encryption | `portal/connections.py` (done) |
| 2 | Connection test (`/api/system/info`) | `portal/connections.py` (done) |
| 3 | Metadata cache service | New: `app/services/dhis2_metadata_cache.py` |
| 4 | Analytics query builder + executor | New: `app/services/dhis2_analytics.py` |
| 5 | Scheduled report runner (reads DHIS2 → generates PDF/PPTX) | `portal_scheduler.py` + `portal/export.py` |
| 6 | Optional data value push back | Extend `dhis2_analytics.py` with write methods |

---

## 11. Summary of Recommendations

1. **Use the DHIS2 Web API exclusively** — `/api/analytics` for reads, `/api/dataValueSets` for writes.
2. **Authenticate with Basic Auth over HTTPS** — credentials encrypted at rest via `CredentialCrypto`; use a dedicated read-only service account.
3. **Use CODE identifier schemes** for cross-system stability and WHO metadata package compatibility.
4. **Cache metadata locally** (24h TTL) to reduce payload and improve performance.
5. **Query analytics with `skipMeta=true`** once the local cache is warm.
6. **Implement resilient HTTP patterns** — async client, exponential backoff, strict timeouts, rate limiting.
7. **Align with WHO HIV metadata package** where present; fall back to manual mapping for custom instances.
8. **Defer tracker API usage** until a case-based patient-level use case is explicitly scoped.

---

*This recommendation is based on DHIS2 Web API documentation (master branch, 2026), WHO DHIS2 Health Data Toolkit guidance, and the existing HIVA platform architecture (FastAPI + asyncpg + Redis + APScheduler).*
