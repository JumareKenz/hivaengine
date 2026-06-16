# Admin Chat Service — Architecture Overview

## Context

The Admin Chat Service (port 8001) is the NL2SQL analytics backend for Hiva's internal staff. It translates natural-language questions into read-only SQL, executes them against customer databases, and returns executive-grade narrative summaries.

This document describes the architecture **after** the v1→v2+ platform migration (May 2026).

---

## High-Level Diagram

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              Clients                                         │
│  Frontend (admin.hiva.chat)  │  WhatsApp Bridge  │  Voice Service          │
└──────────────────────────────┼───────────────────┼─────────────────────────┘
                               │                   │
                               ▼                   ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                        Nginx / Cloudflare Tunnel                             │
│              api.hiva.chat  →  port 8001 (this service)                       │
└─────────────────────────────────────────────────────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                         FastAPI Application (main.py)                        │
│                                                                              │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐│
│  │ v1 Admin    │  │ v1 Agency   │  │ v2 State    │  │ v2 Platform         ││
│  │ /api/v1/    │  │ /api/v1/    │  │ /api/v2/    │  │ /api/v2/platform/*  ││
│  │ admin/*     │  │ agency/*    │  │ states/*    │  │                     ││
│  └─────────────┘  └─────────────┘  └─────────────┘  └─────────────────────┘│
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────────┐│
│  │  Universal NL2SQL Engine (app.core.universal_nl2sql)                    ││
│  │  ├─ Conversational short-circuit                                      ││
│  │  ├─ Intent classification                                             ││
│  │  ├─ Schema cache-first fetch                                          ││
│  │  ├─ Meta-query short-circuit                                          ││
│  │  ├─ Compact DDL prompt builder                                        ││
│  │  ├─ LLM JSON-mode generation (Groq / OpenRouter)                      ││
│  │  ├─ universal_sql_sanitizer (Layer-3 read-only)                       ││
│  │  ├─ DynamicConnectionManager (Layer-2 read-only pools)              ││
│  │  ├─ Retry loop with error feedback                                    ││
│  │  ├─ Executive narrative generation                                    ││
│  │  ├─ Prometheus metrics + audit logging                              ││
│  │  └─ Redis cache (org_id:connection_id namespaced)                   ││
│  └─────────────────────────────────────────────────────────────────────────┘│
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────────┐│
│  │  State-Aware Engine (app.core.nl_to_sql) — 9 Nigerian states only      ││
│  │  ├─ StateContextBuilder (hardcoded MySQL + state joins)               ││
│  │  ├─ StateDatabase (wraps singleton database_service)                  ││
│  │  ├─ IsolationGuard (users.state + states.name patterns)               ││
│  │  └─ Per-state Groq key management + budget tracking                   ││
│  └─────────────────────────────────────────────────────────────────────────┘│
│                                                                              │
└─────────────────────────────────────────────────────────────────────────────┘
                               │
         ┌─────────────────────┼─────────────────────┐
         ▼                     ▼                     ▼
┌──────────────┐    ┌──────────────────┐    ┌─────────────┐
│  PostgreSQL  │    │  Customer DBs    │    │   Redis     │
│  (platform   │    │  (MySQL / PG)    │    │  (cache +   │
│   metadata)   │    │  per-org pools   │    │  rate limit)│
└──────────────┘    └──────────────────┘    └─────────────┘
         │                     │                     │
         ▼                     ▼                     ▼
┌─────────────────────────────────────────────────────────┐
│  Vault (optional)  │  Telegram  │  Schema Sage / Qdrant │
│  ├─ DEK wrapping   │  alerts    │  semantic layer        │
│  └─ Secret rotation  │            │  (future)              │
└─────────────────────────────────────────────────────────┘
```

---

## Design Principles

1. **Never break existing v2 state endpoints.** All 9 state-specific paths (`/api/v2/{code}/query`) remain untouched.
2. **Never delete files immediately.** Retired code is quarantined to `_retired/v1/` for rollback safety.
3. **Dual-layer read-only enforcement.** Every connection type gets both session-level and SQL-level guards.
4. **Org-scoped everything.** Cache keys, Qdrant collections, pools, and audit logs are namespaced by `org_id`.
5. **No plaintext secrets.** Passwords/API keys use AES-256-GCM (DEK) + Vault Transit / HKDF-SHA256 (KEK).
6. **Master key isolation.** `PLATFORM_MASTER_KEY` is only for org registration; it cannot be used to query data.

---

## Core Components

### 1. Universal NL2SQL Engine (`app/core/universal_nl2sql.py`)

Replaces the retired `OrgSQLGenerationPipeline` with a cleaner, fully-async dataclass-based result object.

| Sub-component | Responsibility |
|---------------|----------------|
| `_is_conversational` / `_is_schema_meta_query` | Bypass SQL for greetings / schema introspection |
| `classify_query_intent` | Fast LLM call → category (claims, patients, financial, …) |
| `filter_tables_by_intent` | Cuts schema prompt from N tables to top-12 relevant |
| `_compact_ddl` / `_compact_ddl_filtered` | Converts schema JSON → compact DDL for LLM context window |
| `_build_system_prompt` | Few-shot JSON-mode prompt with rules + examples |
| `_parse_llm_response` | Extracts `{sql, explanation, confidence}` from LLM output |
| `universal_sql_sanitizer.sanitize` | Layer-3 read-only gate |
| `_execute_sql` | Delegates to `DynamicConnectionManager` read-only pool |
| `_narrate` | Executive insight: **Insight → Evidence → Implication** |
| `_scrub_sensitive_columns` / `_redact_pii` | Defense-in-depth before response serialization |
| `_check_cache` / `_set_cache` | Redis TTL caching keyed by `hiva:org:{id}:{conn}:{hash}` |

**Result type:** `UniversalQueryResult` (dataclass) — replaces the opaque v1 `MagicMock`-style return.

### 2. DynamicConnectionManager (`app/core/connection_manager.py`)

Lazy per-org async connection pool registry.

| Feature | Implementation |
|---------|----------------|
| Lazy pool creation | First `get_connection()` call triggers `_build_pool()` |
| Read-only enforcement | MySQL: `SET SESSION TRANSACTION READ ONLY`; Postgres: `default_transaction_read_only=on` |
| Credential scope | Decrypted only inside `_build_pool()` helper; plaintext never assigned to `self` |
| Pool limits | `max_pools_per_org` (default 3); oldest-idle evicted on overflow |
| Idle eviction | Background `AsyncIOScheduler` task every 60s |
| Health monitoring | Background task every 4h updates `consecutive_test_failures` |
| Synced connections | Credentials fetched on-demand from Port 8400 internal endpoint |

### 3. CredentialCrypto (`app/core/credential_crypto.py`)

Envelope encryption for org DB credentials.

```
Layer 1 (DEK)  →  256-bit random AES-GCM key per connection
Layer 2 (KEK)  →  Vault Transit wraps DEK  OR  HKDF-SHA256(MASTER_ENCRYPTION_KEY, salt=org_id)
Storage        →  Wrapped DEK in encryption_key_id column; AES-GCM ciphertext per field
```

### 4. Platform API Router (`app/api/v2/routes.py` — additive)

New endpoints added alongside existing state routes:

| Endpoint | Auth | Purpose |
|----------|------|---------|
| `POST /platform/query` | X-API-Key | Universal NL-to-SQL |
| `POST /platform/orgs` | X-Master-Key | Org registration (one-time key issuance) |
| `GET /platform/orgs/{id}` | X-API-Key | Org metadata lookup |
| `GET /platform/connections` | X-API-Key | List org connections (masked) |

### 5. Auth Dependency Matrix

| Endpoint Set | Auth Scheme | Identity Source |
|--------------|-------------|-----------------|
| `/api/v1/admin/*` | ADMIN_API_KEY (env) | Hardcoded admin |
| `/api/v1/agency/*` | RS256 JWT (Port 8400) + X-API-Key fallback | `org_api_keys` table or JWT claims |
| `/api/v2/states/*` | X-API-Key or Bearer (JWT) | `authenticate()` in `dependencies.py` |
| `/api/v2/platform/*` | X-API-Key | `require_platform_api_key()` — `org_api_keys` hash lookup |
| `/api/v2/platform/orgs` (POST) | X-Master-Key | `require_platform_master_key()` — env-only |

---

## Data Flow: Platform Query (Happy Path)

```
Client ──POST /api/v2/platform/query──► FastAPI
            │
            ▼
    require_platform_api_key()
            │
            ▼
    SHA-256(X-API-Key) ──► org_api_keys table
            │
            ▼
    UniversalNL2SQLEngine.run()
            │
            ├── _check_cache() ──► Redis ──► miss? continue
            │
            ├── classify_query_intent() ──► Groq (10 tokens, 0.0 temp)
            │
            ├── get_cached_schema() ──► platform PostgreSQL ──► miss?
            │   └── refresh_schema_cache() ──► discover_schema() ──► save
            │
            ├── _build_system_prompt(ddl) ──► Groq (1000 tokens, 0.1 temp)
            │
            ├── _parse_llm_response() ──► {sql, explanation, confidence}
            │
            ├── universal_sql_sanitizer.sanitize() ──► LIMIT enforced
            │
            ├── _execute_sql() ──► DynamicConnectionManager ──► read-only pool
            │
            ├── _narrate() ──► Groq (500 tokens, 0.3 temp) ──► PII redaction
            │
            ├── QueryAuditRepository.log() ──► append-only hash chain
            │
            └── _set_cache() ──► Redis (TTL 30 min)
            │
            ▼
    JSON response ──► Client
```

---

## Schema Discovery & Caching

```
org_schema_cache table (PostgreSQL platform DB)
├─ conn_id     → FK to org_db_connections
├─ schema_json → JSONB snapshot
├─ captured_at → TIMESTAMPTZ
└─ expires_at  → TIMESTAMPTZ (default +4h)

discover_schema(conn_row, org_id, manager)
├─ MySQL     → information_schema.COLUMNS + TABLES (estimated_rows)
├─ Postgres  → information_schema.columns + pg_stat_user_tables (n_live_tup)
└─ MongoDB   → 100-document sample per collection (type inference)
```

**MAX_TABLES = 200.** Beyond 200, tables are sorted by `estimated_rows DESC` and only top-200 included in the snapshot. The prompt builder further narrows to 12 via intent classification.

---

## Degradation & Resilience

| Failure Mode | Handling |
|--------------|----------|
| Groq circuit open | v2 state endpoints try cached patterns → apology if none |
| Universal engine LLM failure | Returns `success: false` with `error` field; no 500 |
| Schema not cached | Triggers background crawl; returns "indexing" message to user |
| Redis unavailable | Cache silently disabled; all queries hit DB |
| Platform DB unavailable | Agency + platform endpoints return 503 |
| Customer DB unreachable | `DynamicConnectionManager` throws `ConnectionError`; retry loop attempts up to 3x |
| SQL execution error | Error fed back to LLM for corrected generation (up to MAX_RETRIES) |
| Qdrant unreachable | Fallback to keyword matching (if RAG layer enabled); never 500 |

---

## File Inventory (Post-Migration)

### New / Promoted
- `app/core/universal_nl2sql.py` — universal engine (replaces v1 pipeline)
- `app/models/universal_models.py` — platform API Pydantic models

### Retired (quarantined)
- `app/services/_retired/v1/org_sql_pipeline.py` — old v1 pipeline (937 lines)

### Unchanged (backward compatibility)
- `app/core/nl_to_sql.py` — state-aware engine (v2)
- `app/core/state_context.py` — state prompt builder
- `app/core/state_database.py` — state DB wrapper
- `app/core/groq_state_manager.py` — per-state LLM keys
- `app/core/isolation_guard.py` — state isolation patterns
- All 9 shorthand state endpoints in `app/api/v2/routes.py`

---

## Configuration (`.env`)

```bash
# Platform infrastructure
PLATFORM_DB_URL=postgresql://user:pass@localhost:5432/hiva_platform
PLATFORM_MASTER_KEY=<32-byte-base64-secret>

# Encryption
MASTER_ENCRYPTION_KEY=<32-byte-base64-secret>

# LLM
OPENROUTER_API_KEY=gsk_...
OPENROUTER_BASE_URL=https://api.groq.com/openai/v1

# Rate limiting & cache
REDIS_URL=redis://localhost:6379/0
ORG_CHAT_RATE_LIMIT_PER_HOUR=60
ORG_INSIGHT_RATE_LIMIT_PER_HOUR=20

# Pool management
MAX_POOLS_PER_ORG=3
POOL_IDLE_TIMEOUT_SECONDS=300

# Schema
SCHEMA_CACHE_TTL_SECONDS=14400
INTENT_SCHEMA_MAX_TABLES=12
```

---

## Future Work (Not Yet Implemented)

1. **sqlglot AST validation** — Added to `requirements.txt` (>=23.0.0); integrate into `universal_sql_sanitizer` for dialect-aware parse-tree checks.
2. **Sentence-transformers + Qdrant RAG** — `sentence-transformers>=3.0.0` and `qdrant-client>=1.9.0` already in requirements. Schema Sage semantic layer partially wired; full vector-based schema retrieval pending.
3. **MongoDB SQL generation** — `discover_schema` supports MongoDB, but `_execute_sql` in universal engine currently routes only MySQL/PostgreSQL.
4. **Per-org LLM budget management** — `StateGroqManager` already has per-state budgets; extend to per-org in universal engine.
5. **Schema drift detection** — `SAGE_DRIFT_CHECK_INTERVAL` configured; drift worker runs but automated schema update propagation not yet implemented.
