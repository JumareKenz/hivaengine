# Changelog

All notable changes to the Admin Chat Service.

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

---

## [2.2.0] — 2026-05-02

### Added
- **Universal NL2SQL Engine** (`app/core/universal_nl2sql.py`)
  - Domain-agnostic NL-to-SQL pipeline replacing the retired v1 `OrgSQLGenerationPipeline`.
  - Supports MySQL, PostgreSQL, and MongoDB schema discovery (SQL execution for MongoDB pending).
  - Intent classification for large-schema filtering (cuts prompt from 200 → 12 tables).
  - Conversational short-circuit (greetings / farewells bypass SQL entirely).
  - Schema meta-query short-circuit ("list tables", "what is this db about?" answered directly from cache).
  - Retry loop with error feedback (up to 3 attempts).
  - Executive narrative generation with PII redaction (email, phone, NIN).
  - Redis cache namespaced by `org_id:connection_id`.
  - Prometheus metrics + append-only SHA-256 hash-chained audit logging.
- **Platform API** (additive to `/api/v2` router)
  - `POST /api/v2/platform/query` — universal NL-to-SQL endpoint.
  - `POST /api/v2/platform/orgs` — org registration (master-key gated).
  - `GET /api/v2/platform/orgs/{org_id}` — org metadata lookup.
  - `GET /api/v2/platform/connections` — list org DB connections (masked).
- **New Pydantic models** (`app/models/universal_models.py`)
  - `UniversalQueryRequest`, `UniversalQueryResponse`, `RegisterOrgRequest`, `RegisterOrgResponse`, `OrgOut`, `PlatformConnectionOut`.
- **Dual auth system for platform endpoints**
  - `X-API-Key` — SHA-256 hashed, looked up in `org_api_keys` table; scoped to one org.
  - `X-Master-Key` — `PLATFORM_MASTER_KEY` env var; used **only** for org registration.
- **`PLATFORM_MASTER_KEY` config setting** (`app/core/config.py`).
- **sqlglot** added to `requirements.txt` (>=23.0.0) for future AST-based SQL validation.

### Changed
- `app/api/v2/routes.py` — `_handle_org_query()` now delegates to `UniversalNL2SQLEngine` instead of instantiating `OrgSQLGenerationPipeline`.
- `app/api/v1/agency/chat.py` — `chat_query()` endpoint now uses `get_universal_engine()`.
- `app/api/v1/admin.py` — admin query endpoint now uses `get_universal_engine()`.
- `main.py` — added `init_universal_engine()` call in application lifespan.
- `app/core/config.py` — added `PLATFORM_MASTER_KEY` field.

### Retired
- `app/services/org_sql_pipeline.py` → quarantined to `app/services/_retired/v1/org_sql_pipeline.py`
  - All runtime imports removed; file preserved for rollback safety.

### Fixed
- `tests/test_integration.py` — removed stale `bauchi` assertion (state config has 9 codes, not 10).
- `tests/test_org_state_routing.py` — updated mocks from `OrgSQLGenerationPipeline` to `get_universal_engine()`.
- `app/api/v2/routes.py` — `_handle_org_query()` now catches engine exceptions gracefully instead of leaking 500s.

### Security
- Master key (`PLATFORM_MASTER_KEY`) is SHA-256 hashed before comparison — never stored or logged in plaintext.
- `X-Master-Key` is rejected on all query endpoints; it is only valid for `POST /platform/orgs`.
- `scrub_sensitive_columns` exported from universal engine for backward-compatible v1 bridge usage.

### Tests
- 133 non-agency tests pass (up from 128 before migration).
- All v2 state endpoint tests pass unchanged (backward compatibility verified).
- Import tests confirm: `main.py`, `v2.routes`, `v1.chat`, `v1.admin`, `universal_nl2sql` load cleanly.

---

## [2.1.0] — 2026-04-30

### Added
- Phase 0–4 org DB connection infrastructure (`DynamicConnectionManager`, `CredentialCrypto`, platform PostgreSQL).
- `/api/v1/agency/connections` CRUD + test endpoint.
- `/api/v1/agency/chat/query` NL-to-SQL against org-owned databases.
- `OrgSQLGenerationPipeline` with intent classification, schema caching, and retry loop.
- `schema_discovery.py` — MySQL, PostgreSQL, MongoDB schema crawlers.
- `universal_sql_sanitizer.py` — three-layer read-only enforcement.
- Per-org rate limiting via Redis sliding window.
- Connection health monitor with background scheduler.

### Security
- AES-256-GCM field-level encryption for DB credentials.
- DEK wrapping via Vault Transit or HKDF-SHA256 local fallback.
- Read-only session enforcement on every pool creation.
- Sensitive column stripping (`password`, `secret`, `token`, …) before API response.

---

## [2.0.0] — 2026-02-14

### Added
- V2 state-isolated endpoints (`/api/v2/states/{code}/query`).
- `StateAwareSQLEngine` with per-state Groq keys and budget tracking.
- `IsolationGuard` enforcing `users.state` + `states.name` filter patterns.
- `StateContextBuilder` with hardcoded MySQL DDL + state-specific few-shot examples.
- Circuit breaker + degradation strategy for LLM failures.
- Redis-backed query cache with time-bucket key isolation.
- Security audit logging + tracing spans.
- Telegram alert system for anomaly notifications.
- Morning briefing scheduler with clinical report generation.

---

## [1.x] — 2025-12 to 2026-01

### Added
- V1 admin chat endpoints (`/api/v1/admin/query`, `/api/v1/admin/chat-with-db`).
- Legacy SQL generator (`sql_generator.py`) hardcoded to HIP MySQL schema.
- Vanna AI integration (optional, fallback to legacy generator).
- Domain router + schema mapper for intelligent table routing.
- RS256 JWT auth via Port 8400 public key.

---

## Migration Notes

### From v2.1.x → v2.2.0
No breaking changes for existing callers. The platform API is **additive**.

**Action required:**
1. Set `PLATFORM_MASTER_KEY` in `.env` (generate with `python -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"`).
2. Run `pip install -r requirements.txt` to pick up `sqlglot`.
3. (Optional) If you have tests importing `OrgSQLGenerationPipeline` directly, update them to import from `app.core.universal_nl2sql`.

### Rollback
If the universal engine causes issues:
1. Restore imports in `app/api/v2/routes.py`, `app/api/v1/agency/chat.py`, and `app/api/v1/admin.py` to point at `app.services.org_sql_pipeline`.
2. Move `app/services/_retired/v1/org_sql_pipeline.py` back to `app/services/org_sql_pipeline.py`.
3. Restart the service.

---

## Contributors
- Platform API design & universal engine: OpenCode (AI agent)
- Original v1 pipeline + v2 state engine: Hiva engineering team
