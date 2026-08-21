# HIVA DHIS2 Backend Audit

**Date:** 2026-06-19  
**Scope:** Full backend investigation against ASPIRE-GAC SRHR Performance Dashboard requirements  
**Repository:** /opt/hiva  
**Branch:** feat/public-voice-message-persistence

---

## Part 1 — Investigation Findings

### 1.1 Repository Orientation

**Framework & Runtime:**
- Python 3.12 (confirmed via venv paths)
- FastAPI 0.104+/0.109+ (depending on service)
- Uvicorn (ASGI server)
- Pydantic 2.x for data validation

**Services Architecture (microservices):**
| Service | Port | Purpose |
|---------|------|---------|
| Main RAG | 8000 | Provider knowledge base, clinical decision support |
| Admin Chat | 8001 | DHIS2 analytics, NL query, chat, reporting (HIVA Agent) |
| Chatbot Platform | 8400 | Multi-tenant state chatbots, claims vetting, RAG |
| Voice Service | 8500 | WebSocket/HTTP voice interaction (STT/TTS) |
| Super Admin | 8600 | Platform control plane (IP-restricted) |
| NGINX Gateway | 80/443 | API routing, TLS termination |

**Database Engines:**
- PostgreSQL 15+ (primary — platform metadata, chatbot data, org connections)
- MySQL 8.0 (analytics read-only — HIP clinical data)
- Redis 7 (caching, sessions, Celery broker, conversation persistence)
- Qdrant (vector database for RAG embeddings)

**ORM/Query Builder:**
- SQLAlchemy 2.0 with asyncio (chatbot_platform)
- asyncpg direct (admin_chat platform DB — raw SQL via connection pool)
- aiomysql (HIP MySQL access)

**Job/Queue System:**
- APScheduler (asyncio) — admin_chat report scheduling, morning briefings
- Celery + Redis — chatbot_platform document processing, analytics, cleanup

**LLM Client/SDK:**
- Groq API (OpenAI-compatible endpoint) — primary LLM provider
- RunPod GPU endpoint (Qwen2.5-7B) — secondary/legacy for SQL generation
- AWS Bedrock (boto3) — claims vetting AI recommendations
- All via raw HTTP (aiohttp/httpx), no LangChain orchestration in production paths

**DHIS2 Client:**
- Custom implementation via httpx.AsyncClient
- Files: `services/ai/admin_chat/app/services/dhis2_analytics.py`, `dhis2_metadata_cache.py`, `dhis2_nl_query.py`

**Authentication Pattern:**
- RS256 JWT (issued by chatbot_platform via Vault Transit, verified by admin_chat)
- HS256 JWT (portal self-registered users)
- API key authentication (SHA-256 hashed, stored in DB)
- Platform admin key (environment variable)
- Three-tier role model: `platform_admin`, `org_admin`, `org_viewer`

**Dependencies (key packages — from requirements.txt):**
- httpx, aiohttp (HTTP clients)
- APScheduler, croniter (scheduling)
- reportlab, python-pptx, openpyxl (export generation)
- sentence-transformers, pgvector, qdrant-client (embeddings/RAG)
- cryptography, hvac (encryption, Vault)
- vanna (SQL generation)
- sqlglot (SQL AST parsing)
- boto3 (AWS Bedrock)
- alembic (migrations)

**Configuration Surface (.env.template):**
- GROQ_API_KEY (LLM)
- JWT keys (RS256 key pair paths)
- PostgreSQL, MySQL, Redis, Qdrant connection strings
- Feature flags: VOICE_ENABLED, TRIAGE_AGENT_ENABLED, MULTILINGUAL_ENABLED, REPORTING_ENABLED, WHATSAPP_ENABLED, VOICE_TEST_UI_ENABLED
- Vault configuration (URL, role/secret IDs)
- Telegram alerting
- Email (Resend API or SMTP)
- MASTER_ENCRYPTION_KEY (for credential envelope encryption)

---

### 1.2 DHIS2 Integration Layer

**Connection Model:**
- **Multi-instance, per-org** — `dhis2_connections` table stores per-org encrypted credentials
- Each org can have multiple DHIS2 connections (display_name, URL, encrypted username/password)
- Status lifecycle: testing → active → revoked
- Credentials encrypted with per-org DEK (HKDF-derived or Vault Transit wrapped)
- File: `alembic/versions/005_add_portal_tables.py`

**Org-Unit Hierarchy:**
- Fetched via DHIS2 REST API (`/api/organisationUnits.json`), paginated (500/page)
- Cached in `dhis2_org_unit_cache` table: `uid, code, display_name, short_name, level, parent_uid`
- Indexed by `connection_id` and `level`
- Maximum depth: no hard limit — stores whatever DHIS2 returns (Nigeria typically 6 levels: National → State → LGA → Ward → Community → Facility)
- Cache TTL: 24 hours (constant `CACHE_TTL_SECONDS`), refresh triggered manually via endpoint
- Hierarchy navigation supports: `USER_ORGUNIT`, `LEVEL-n`, `LEVEL-n;parent_uid`
- File: `services/ai/admin_chat/app/services/dhis2_metadata_cache.py`

**Indicators & Data Elements:**
- Both fetched via DHIS2 REST API, paginated, stored in separate cache tables
- `dhis2_indicator_cache`: uid, code, display_name, short_name, description, numerator, denominator, annualized
- `dhis2_data_element_cache`: uid, code, display_name, short_name, description, value_type, aggregation_type
- Distinction is maintained: indicators have numerator/denominator; data elements have value_type/aggregation_type
- Search: ILIKE pattern matching on display_name and code, supports multi-word AND queries
- File: `services/ai/admin_chat/app/services/dhis2_metadata_cache.py`

**Analytics Queries:**
- Direct calls to DHIS2 `/api/analytics.json` with dimension parameters
- Supports: `dx` (data elements/indicators), `pe` (periods), `ou` (org units)
- Period formats: relative (LAST_MONTH, LAST_4_QUARTERS, THIS_YEAR, etc.) and absolute (2024Q1, 202401, etc.)
- Input/output ID schemes: UID, CODE, NAME
- Includes: skipMeta, includeNumDen, filters
- Timeout: 120 seconds
- Retry logic: when mixed dx (indicators + data elements) returns 0 rows, retries with each type separately
- File: `services/ai/admin_chat/app/services/dhis2_analytics.py`

**Caching Layer:**
- Metadata caching: PostgreSQL tables (no Redis cache for analytics responses currently)
- Redis is available (`REDIS_URL` configured, max 50 connections) but used for session/rate limiting, not analytics response caching
- Staleness: manual refresh via endpoint; 24h TTL constant exists but is not enforced at query time (no automatic expiry check)

**Indicator Grouping:**
- No formal "indicator set" or "dataset" concept in the codebase
- The NL query service has `PROGRAM_KEYWORDS` dict that maps program names (TB, malaria, immunization, MNCH, nutrition, HIV, COVID, screening, WASH) to keyword patterns for filtering search results
- This is a search-time classification, not a persisted grouping
- File: `services/ai/admin_chat/app/services/dhis2_nl_query.py` lines 44-55

---

### 1.3 AI/LLM Orchestration Layer

**Primary Provider:**
- Groq API via OpenAI-compatible `/chat/completions` endpoint
- Model: `openai/gpt-oss-120b`
- Circuit breaker protection (5 failures → 30s recovery)
- File: `services/ai/admin_chat/app/services/groq_client.py`

**Secondary Provider (admin_chat only):**
- RunPod GPU endpoint (Qwen/Qwen2.5-7B-Instruct-GPTQ-Int4)
- Used for SQL generation (low temperature 0.1)
- Automatic fallback to Groq on 404/502/503
- File: `services/ai/admin_chat/app/services/llm_client.py`

**Tertiary Provider (chatbot_platform vetting):**
- AWS Bedrock (via boto3)
- Used for claims vetting AI recommendations
- Rule-based fallback if Bedrock unavailable

**Narrative Generation:**
- Exists in `dhis2_nl_query.py` → `_narrate_results()` method
- System prompt instructs LLM to act as health intelligence analyst
- Produces 233-word max markdown-formatted narrative from analytics data
- Fallback: rule-based template summarizing stats (total, avg, range, trend direction)
- Temperature: 0.3, max_tokens: 600
- File: `services/ai/admin_chat/app/services/dhis2_nl_query.py` lines 709-810

**Insight Generation (separate service):**
- `InsightGenerator` class produces executive-grade Insight → Evidence → Implication narratives
- Used for org database analytics, not DHIS2 specifically
- File: `services/ai/admin_chat/app/services/insight_generator.py`

**Entity Resolution / Fuzzy Matching:**
- Multi-word ILIKE search on metadata cache tables
- Program keyword matching for indicator classification
- Org unit name matching from natural language (regex-extracted location names)
- No dedicated entity-resolution library (no fuzzywuzzy/rapidfuzz/spaCy NER)
- File: `services/ai/admin_chat/app/services/dhis2_nl_query.py` lines 442-486

**Token/Cost Controls:**
- max_tokens parameter on every LLM call (typically 150-2000)
- Circuit breaker (5 failures → trip)
- Per-org rate limits: 60 chat/hr, 20 insight/hr (admin_chat)
- Per-IP rate limits: 60 req/min (chatbot_platform)
- No explicit dollar-cost tracking or token budget system

---

### 1.4 Data Validation & Quality Layer

**DHIS2-Native Validation:**
- Outlier detection: `/api/outlierDetection` endpoint
  - Algorithms: Z_SCORE, MOD_Z_SCORE, MIN_MAX
  - Configurable threshold (default 2.5σ)
  - Max results configurable (default 500)
- Validation rules: `/api/validationRules` and `/api/dataAnalysis/validationRules`
  - Fetch rules by ID with full expressions (leftSide, operator, rightSide)
  - Run validation against date range & org unit
  - Can persist results in DHIS2
- File: `services/ai/admin_chat/app/services/dhis2_analytics.py` lines 233-553

**Intent-Based Quality Classification:**
- `DHIS2IntentClassifier` classifies queries into: data_query, data_validation, data_quality_check, report_generation, general_conversation
- Regex patterns detect quality-related terms (outlier, anomaly, z-score, completeness)
- File: `services/ai/admin_chat/app/services/dhis2_intent_router.py`

**Clinical Anomaly Detection:**
- `query_clinical_anomalies(date)` — condition spikes (>2× 7-day average), silent facilities (>48h)
- Hardcoded in `clinical_reporting.py`, operates on HIP MySQL data
- File: `services/ai/admin_chat/app/services/clinical_reporting.py`

**Insights Engine (SQL-template anomaly detection):**
- `anomaly_detection` template: finds claims with amounts >3σ above average
- Monthly summary, trend analysis, facility performance ranking
- File: `services/ai/admin_chat/app/services/insights_engine.py`

**Reusability Assessment:**
- The outlier detection is a thin wrapper around DHIS2's native API — callable but depends on DHIS2 doing the computation
- The clinical anomaly detection (>2× average, silent facilities) is tightly coupled to HIP MySQL clinical data and specific tables
- The insights engine SQL templates are hardcoded for claims data — not reusable for DHIS2 analytics without modification
- **No general-purpose statistical utility module exists** (no mean/stddev/percentile/z-score/trend-detection library in the codebase)
- The NL query service has a simple trend calculation: `_calculate_trend()` comparing first-half vs second-half averages — 15 lines, not extracted as a reusable utility

---

### 1.5 Reporting & Scheduling Layer

**Scheduled Jobs:**
- APScheduler (AsyncIOScheduler) with cron triggers
- Two scheduler instances:
  1. `portal_scheduler.py` — manages `hiva_schedules` table (recurring data refresh)
  2. `report_scheduler.py` — manages `report_jobs` table (HIVA Agent reports)
- Recovery at startup: loads all active jobs from DB and re-registers with APScheduler
- Idempotency: `clinical_report_log` table prevents duplicate sends
- File: `services/ai/admin_chat/app/services/report_scheduler.py`, `portal_scheduler.py`

**Report Output Assembly:**
- PDF: ReportLab library (programmatic PDF with tables, styled headers, A4 landscape)
- PPTX: python-pptx (PowerPoint export)
- Excel: openpyxl (worksheet generation)
- File storage: local filesystem (`/output/` directory)
- No signed URLs or cloud storage (files served directly via FileResponse)
- File: `services/ai/admin_chat/app/api/v1/portal/export.py`

**Report Template System:**
- Report jobs store `report_config` as JSONB: `{orgUnits, periods, indicators, dataElements}`
- Output format: pdf or excel
- Notification channels: email (Resend/SMTP), in_app
- The template structure is data-driven (JSONB config per job), not a rigid template file system
- Adding a new report type (e.g. "policy brief") could be done by adding new logic in the job execution path without touching existing report configurations
- File: `services/ai/admin_chat/app/api/v1/portal/report_jobs.py`

**Clinical Reporting (Daily Flash / Weekly Summary):**
- `generate_daily_flash(date)` — template-based, <1000 chars, highlights anomalies
- `generate_weekly_summary()` — LLM-generated <400 word 3-paragraph briefing
- These are separate from the DHIS2 report jobs — they operate on HIP MySQL data
- File: `services/ai/admin_chat/app/services/clinical_reporting.py`

---

### 1.6 Data Model & Persistence

**Admin Chat Platform DB (PostgreSQL, asyncpg direct):**

Migrations: Alembic, 8 numbered versions (001-008) with explicit up/downgrade functions.

| Table | Purpose |
|-------|---------|
| `orgs` | Organization entities (slug, name, tier, db_conn_limit) |
| `org_db_connections` | Encrypted org database credentials |
| `org_schema_cache` | Schema snapshot (JSONB) per connection |
| `query_audit_log` | Hash-chained append-only query audit trail |
| `sage_semantic_mappings` | UID↔name glossary for Schema Sage |
| `sage_connection_crawls` | Metadata fetch status |
| `dhis2_connections` | Per-org DHIS2 server credentials (encrypted) |
| `hiva_schedules` | Recurring schedule definitions |
| `dhis2_indicator_cache` | Cached indicator metadata |
| `dhis2_data_element_cache` | Cached data element metadata |
| `dhis2_org_unit_cache` | Cached org unit hierarchy |
| `portal_users` | Self-registered portal user accounts |
| `chat_sessions` | Multi-turn conversation persistence |
| `report_jobs` | HIVA Agent scheduled report definitions |
| `report_runs` | Execution history for report jobs |
| `clinical_report_log` | Idempotency log for clinical reports |

**Chatbot Platform DB (PostgreSQL, SQLAlchemy ORM):**

Migrations: Alembic, 8 versions (001-008).

| Table | Purpose |
|-------|---------|
| `organizations` | Multi-tenant orgs (slug, state_code, password_hash, org_role) |
| `api_keys` | SHA-256 hashed API keys per org |
| `chatbots` | RAG chatbot definitions (system_prompt, brand, confidence settings) |
| `documents` | Uploaded document metadata |
| `document_chunks` | Chunked content with pgvector embeddings (768-dim) and tsvector |
| `conversations` | Conversation sessions |
| `messages` | Individual messages with confidence/grounding metadata |
| `org_db_connections` | Encrypted org database connections |
| `audit_logs` | NDPR-compliant audit trail (7-year retention) |
| `billing_plans`, `usage_records` | Billing/usage tracking |

**Scoring/Ranking/Index — DOES NOT EXIST:**
- Confirmed: no table, column, or service named "score," "ranking," "benchmark," or "index" exists in any schema or migration relating to DHIS2 performance measurement
- The `confidence_score` on messages is RAG retrieval confidence, unrelated to health performance scoring

**Geospatial Data — DOES NOT EXIST:**
- `dhis2_org_unit_cache` stores: uid, code, display_name, short_name, level, parent_uid
- No latitude, longitude, coordinates, boundary, or polygon columns
- No PostGIS extension enabled
- DHIS2 itself stores coordinates on org units, but this backend does not fetch or cache them

**Migration Conventions:**
- Alembic with numbered revision IDs (string: "001", "002", etc.)
- `down_revision` links form a linear chain
- Migrations use raw SQL via `op.execute()` (admin_chat) or SQLAlchemy ORM (chatbot_platform)
- Auto-migrate at startup in dev (`PLATFORM_DB_AUTO_MIGRATE=True`); manual in production

---

### 1.7 Access Control, Compliance, and Hosting/Deployment

**Role/Permission Model:**
- Three-tier (informal but functional):
  - `platform_admin` — full cross-org access
  - `org_admin` — CRUD within own org
  - `org_viewer` — read-only within own org
- Stored in JWT claims (`org_role` field)
- No granular permission system (no feature-level or data-level ACLs)
- Safety governance module (`safety_governance.py`) enforces role-based query restrictions (admin/analyst/public)
- Super Admin service has IP allowlist middleware (separate authentication)

**Audit Logging:**
- `query_audit_log` (admin_chat): hash-chained, append-only, captures NL query + generated SQL + execution metrics
- `audit_logs` (chatbot_platform): NDPR-compliant with 7-year retention, JSONB details, GIN index
- Request logger middleware: JSON structured logs with correlation ID, latency, client IP

**Current Hosting:**
- Native deployment on a VPS (not Docker in production — per memory file)
- Services run as uvicorn processes (likely systemd-managed based on super_admin `/services` endpoint)
- PostgreSQL 16 native installation
- Domain: api.hiva.chat (NGINX with TLS)
- No infrastructure-as-code files found (no Terraform, Ansible, CloudFormation)
- No CI/CD pipeline configuration found in repo (no .github/workflows, no Jenkinsfile)
- docker-compose.yml exists for development environment only

**DHIS2-Native App Feasibility:**
- The backend currently requires its own authentication (RS256 JWT or API key) distinct from DHIS2's user accounts
- The portal auth (`portal/auth.py`) issues HS256 JWTs for self-registered users — completely independent of DHIS2 auth
- However: the DHIS2 connection model stores per-org DHIS2 credentials — the system already authenticates *to* DHIS2, just not *from* DHIS2
- A DHIS2 custom app (App Platform) could consume this backend if:
  1. An auth bridge is built that accepts DHIS2 session tokens/OAuth2 and maps them to the backend's org/user model
  2. CORS is configured to allow the DHIS2 instance's origin
  3. The backend remains as a separate service (the DHIS2 custom app would be a thin frontend calling this API)
- This is a "frontend embedding" model, not a "backend embedding" model — the compute stays separate
- **Assessment: moderate effort for auth bridge; no fundamental architectural blocker**

**Infrastructure Portability:**
- Environment variable driven (no hardcoded paths except `/opt/hiva/keys/` for JWT keys)
- Database connections via DSN strings in env vars
- Redis via URL
- File storage: `/output/` (local) — would need migration to shared storage
- LLM: external APIs (Groq, RunPod) — location-independent
- Dependencies: Python venv with requirements.txt — reproducible
- **Assessment: portable with effort** — main concerns are:
  1. JWT key file paths (configurable via env, but currently hardcoded default)
  2. Local file storage for reports
  3. No containerized production deployment (would need to be created)
  4. Government infra may not have Qdrant/Redis — needs dependency audit

---

### 1.8 Test Coverage & Operational Safety Nets

**Test Infrastructure:**
- 5,192 test files found (vast majority are ad-hoc/manual test scripts, not automated suites)
- No pytest.ini or pyproject.toml test configuration at repository root
- `/opt/hiva/tests/` directory has subdirectories (unit/, integration/, stress/, accuracy/) but they are empty
- Primary test file: `tests/test_fixes_comprehensive.py` — tests 7 specific fixes
- Many `test_*.py` files scattered in service directories — these are one-off manual validation scripts, not automated regression suites

**Automated Test Coverage:**
- **Effectively zero automated regression coverage.** No CI pipeline, no test runner configuration, no coverage reports.
- The test files that exist are exploratory/validation scripts run manually during development

**Staging/Test Environment:**
- No evidence of a separate staging DHIS2 instance in the codebase
- The system connects to whatever DHIS2 URL is configured per-org — a test org could point to a test DHIS2, but this is not formalized
- No environment separation (dev/staging/prod) beyond the `.env` DEBUG flag

**Feature Flags:**
- Six boolean environment-variable flags exist (`shared/feature_flags.py`)
- `require_flag()` FastAPI dependency returns 404 if disabled
- Pattern is established and works — new capabilities can follow this pattern

**Versioned Routes:**
- `/api/v1/` and `/api/v2/` coexist (v2 adds state isolation)
- No formal API versioning strategy or deprecation timeline beyond `MIGRATION_PHASE` env var (grace → warning → deprecation → sunset)

---

## Part 2 — Gap Assessment

### Capability Classification Table

| # | Capability | Classification | Evidence |
|---|-----------|---------------|----------|
| 1 | Composite SRHR Performance Index (0-100 score) | **ABSENT** | No scoring, index calculation, weighting, or composite metric logic exists anywhere. No `score` tables, no aggregation formulas. |
| 2 | Predictive Analytics (trends, anomalies, forecasting) | **PARTIAL** | Trend detection: simple first-half/second-half average comparison in `dhis2_nl_query.py:_calculate_trend()`. Anomaly detection: DHIS2 native outlier API wrapper (`detect_outliers()`), clinical anomaly spike detection (>2× 7-day avg). Missing: no forecasting (no ARIMA/Prophet/statistical models), no stock-out risk, no service-decline prediction, no general-purpose time-series analysis. |
| 3 | Three Distinct User-Facing Data Layers | **PARTIAL** | Role-based access exists (platform_admin/org_admin/org_viewer) with different data access levels. Safety governance restricts query scope by role. Missing: no concept of "governance layer" vs "technical layer" vs "community layer" with different aggregation levels, data shapes, or visualization vocabularies. The three tiers described in the RFP (aggregate governance, operational, facility-simplified) do not map to the current two-tier viewer/admin model. |
| 4 | Cross-State & LGA Benchmarking/Ranking | **ABSENT** | No ranking, benchmarking, or comparative scoring logic exists. The analytics service queries data at specified org-unit levels but performs no cross-unit comparison, percentile ranking, or performance classification. |
| 5 | Geospatial Outputs (heat maps, coordinates/boundaries) | **ABSENT** | No latitude/longitude stored in org-unit cache. No PostGIS. No boundary polygon data. DHIS2 stores coordinates on org units, but this backend does not fetch the `coordinates` or `geometry` fields — only `id, code, displayName, shortName, level, parent[id]`. |
| 6 | AI-Generated Narrative (policy-brief quality) | **PARTIAL** | Narrative generation exists: LLM-powered result narration in `dhis2_nl_query.py` (233 words max, markdown, analyst tone). Insight generator produces Insight→Evidence→Implication format. Daily flash and weekly summary in `clinical_reporting.py`. Missing: "policy brief" level is materially more sophisticated — multi-page, structured recommendations, governance audience framing, action items, benchmarking context. Current narratives are single-paragraph data summaries, not strategic documents. |
| 7 | NDPA/FMOH Compliance (data residency, access control, audit) | **PARTIAL** | Audit logging exists (hash-chained query log + NDPR-compliant audit_logs table with 7-year retention). Role-based access control exists. Credential encryption exists (AES-256-GCM, Vault Transit). Missing: formal data residency documentation, data processing records, consent management workflow, data subject access request handling, DPO designation, formal privacy impact assessment infrastructure. The technical building blocks (encryption, audit, RBAC) are solid; the governance/process layer is absent. **Update (2026-08-06)**: Groq, the primary LLM provider referenced above (§1.6/Infrastructure Portability), is confirmed BAA-covered as of 2026-07 — see `docs/platform/adr/ADR-011-phi-deidentification-choke-point.md`'s 2026-08-06 update for the reference and for a related finding (several code paths were found sending raw, unclassified data to this provider before this platform's own PHI transform ran, independent of the provider's coverage status; most fixed, one — a clinical-note free-text field with no de-identification pipeline — still open as of this note). This audit's own "formal privacy impact assessment infrastructure... absent" finding stands; a BAA with a vendor is not a substitute for that documentation. |
| 8 | Hosted within DHIS2 Architecture | **ABSENT** | Current architecture is a fully standalone backend that calls DHIS2 as an external API. No DHIS2 custom app exists. No auth delegation from DHIS2 sessions. No deployment on government infrastructure. The system lives on a private VPS at api.hiva.chat. Moving "within DHIS2 architecture" requires either: (a) building a DHIS2 custom-app frontend + auth bridge, or (b) redeploying to government infra, or both. Neither has been started. |

### Natural Extension Points

| Capability | Best Extension Point |
|-----------|---------------------|
| 1. SRHR Performance Index | New service alongside `dhis2_analytics.py`, consuming its `query_analytics()` method. New tables in admin_chat platform DB. |
| 2. Predictive Analytics | Extend existing `_calculate_trend()` pattern. Build statistical utility module. Consume existing outlier detection. |
| 3. Three Data Layers | Extend existing role model with new roles/tiers. New aggregation endpoints alongside existing portal routes. |
| 4. Benchmarking/Ranking | New service consuming scoring engine output. New routes under `/api/v1/portal/benchmarking/`. |
| 5. Geospatial | Extend `dhis2_org_unit_cache` with coordinate columns. Modify `_fetch_org_units()` to include `coordinates` field. |
| 6. Policy Brief Narrative | Extend existing report_jobs system with new `report_type`. New LLM prompt template. Existing PDF generation infrastructure. |
| 7. Compliance | Extend existing audit_logs. Add formal consent tracking. Policy documentation (non-code). |
| 8. DHIS2 Integration | Auth bridge service. Frontend DHIS2 custom app (separate repo). Deployment documentation. |
