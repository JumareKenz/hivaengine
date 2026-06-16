# Admin Chat Platform API Reference

## Base URL
```
https://api.hiva.chat/api/v2
```

---

## Authentication

Two authentication schemes are supported on the platform endpoints.

### 1. Org API Key (X-API-Key)
Used for **all** platform query and metadata endpoints.

```bash
curl -H "X-API-Key: hiva-org-..." \
     https://api.hiva.chat/api/v2/platform/query
```

- Keys are SHA-256 hashed server-side; the raw key is shown **once** at creation.
- Revoked or expired keys return `401 Unauthorized`.
- Each key is scoped to a single organisation.

### 2. Master Key (X-Master-Key)
Used **only** for org registration (`POST /platform/orgs`).

```bash
curl -H "X-Master-Key: <PLATFORM_MASTER_KEY>" \
     -X POST https://api.hiva.chat/api/v2/platform/orgs
```

- Set via the `PLATFORM_MASTER_KEY` environment variable.
- SHA-256 hashed before comparison — never stored in plaintext.
- **Never usable** as a query API key.

---

## Endpoints

### `POST /platform/query`
Execute a natural-language query against your organisation's primary (or explicitly selected) database.

**Headers**
| Header | Value |
|--------|-------|
| `Content-Type` | `application/json` |
| `X-API-Key` | `<your-org-api-key>` |

**Request Body** (`UniversalQueryRequest`)
```json
{
  "query": "How many claims were submitted last month?",
  "connection_id": null,
  "session_id": null,
  "narrate": true,
  "max_rows": 1000
}
```

**Response** (`UniversalQueryResponse`)
```json
{
  "success": true,
  "query_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
  "sql_query": "SELECT COUNT(*) AS claim_count FROM claims WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 1 MONTH)",
  "data": [{"claim_count": 1427}],
  "data_column_names": ["claim_count"],
  "row_count": 1,
  "answer": "**Insight**: 1,427 claims were submitted last month.",
  "explanation": "Counts claims filtered to the last month",
  "confidence": 0.92,
  "execution_ms": 1240,
  "source": "groq_v2",
  "intent": "claims",
  "error": null
}
```

**Error Responses**
| Status | Meaning |
|--------|---------|
| `400` | Invalid request body |
| `401` | Missing or invalid X-API-Key |
| `403` | Org scope mismatch |
| `503` | Platform DB or Universal engine unavailable |

---

### `POST /platform/orgs`
Register a new organisation on the platform.

**Headers**
| Header | Value |
|--------|-------|
| `Content-Type` | `application/json` |
| `X-Master-Key` | `<PLATFORM_MASTER_KEY>` |

**Request Body** (`RegisterOrgRequest`)
```json
{
  "org_name": "Acme Healthcare",
  "tier": "standard",
  "contact_email": "admin@acme.health",
  "metadata": { "region": "NG", "plan": "basic" }
}
```

**Response** (`RegisterOrgResponse`)
```json
{
  "org_id": "550e8400-e29b-41d4-a716-446655440000",
  "org_name": "Acme Healthcare",
  "tier": "standard",
  "api_key_raw": "hiva-org-a1b2c3d4e5f67890...",
  "api_key_prefix": "hiva-org-a1b2",
  "created_at": "2026-05-02T12:34:56Z"
}
```

> **Warning:** `api_key_raw` is shown **exactly once**. Store it securely — it cannot be retrieved later.

---

### `GET /platform/orgs/{org_id}`
Retrieve organisation metadata.

**Headers**
| Header | Value |
|--------|-------|
| `X-API-Key` | `<your-org-api-key>` |

**Response** (`OrgOut`)
```json
{
  "org_id": "550e8400-e29b-41d4-a716-446655440000",
  "org_name": "Acme Healthcare",
  "tier": "standard",
  "db_conn_limit": 3,
  "created_at": "2026-05-02T12:34:56Z"
}
```

---

### `GET /platform/connections`
List database connections registered for your organisation.

**Headers**
| Header | Value |
|--------|-------|
| `X-API-Key` | `<your-org-api-key>` |

**Response** (`List[PlatformConnectionOut]`)
```json
[
  {
    "connection_id": "conn-1234-abcd",
    "display_name": "Production PostgreSQL",
    "db_type": "postgresql",
    "status": "active",
    "is_primary": true,
    "last_tested_at": "2026-05-01T08:00:00Z"
  }
]
```

---

## Rate Limits
Per-org sliding-window limits are enforced via Redis:

| Tier | Chat Queries / Hour | Insights / Hour |
|------|---------------------|-----------------|
| standard | 60 | 20 |
| enterprise | 500 | 200 |
| trial | 20 | 5 |

Exceeded limits return `429 Too Many Requests` with `X-RateLimit-Reset` header.

---

## Query Pipeline (How It Works)

1. **Auth** → X-API-Key hashed & looked up in `org_api_keys`
2. **Resolve connection** → primary connection auto-selected if `connection_id` omitted
3. **Conversational short-circuit** → greetings / farewells bypass SQL entirely
4. **Intent classification** → fast LLM call categorises query (claims, patients, financial, …)
5. **Schema fetch** → cache-first (`org_schema_cache` TTL 4h); live discovery on miss
6. **Meta-query short-circuit** → "list tables" answered directly from schema, no SQL
7. **Prompt build** → compact DDL + few-shot examples sent to Groq / OpenRouter
8. **SQL generation** → JSON-mode `{sql, explanation, confidence}`
9. **Sanitisation** → universal_sql_sanitizer enforces read-only + row cap + byte limit
10. **Execution** → DynamicConnectionManager read-only pool (MySQL / PostgreSQL)
11. **Retry loop** → up to 3 attempts with error feedback to LLM
12. **Narrative** → executive-grade insight from results (PII-redacted)
13. **Audit** → append-only `query_audit_log` with SHA-256 hash chain
14. **Cache** → successful results cached under `hiva:org:{org_id}:{conn_id}:{hash}`

---

## Security Guarantees

| Layer | Mechanism |
|-------|-----------|
| Credential storage | AES-256-GCM per-field; DEK wrapped by Vault Transit or HKDF-SHA256 |
| Pool level | `SET SESSION TRANSACTION READ ONLY` (MySQL) / `default_transaction_read_only=on` (Postgres) |
| SQL level | `universal_sql_sanitizer` blocks DDL/DML/multi-statement/block comments |
| Result level | Sensitive columns (`password`, `secret`, `token`, …) stripped before response |
| Narrative level | Email, phone, NIN patterns replaced with `[REDACTED_*]` |

---

## State Endpoints (Unchanged)

The existing v2 state-isolated endpoints remain fully operational:

- `GET /api/v2/states`
- `GET /api/v2/states/{state_code}/context`
- `POST /api/v2/states/{state_code}/query`
- `POST /api/v2/{state_code}/query` (shorthand)
- `GET /api/v2/{state_code}/context` (shorthand)

Auth: `X-API-Key` (admin) or RS256 JWT (org user).

---

## Version
`2.2.0` — Universal NL2SQL engine + Platform API layer
