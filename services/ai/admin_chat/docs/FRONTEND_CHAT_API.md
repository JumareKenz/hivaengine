# Hiva Chat API — Frontend Integration Guide

Base URL: `https://<your-domain>` (all paths below are relative)

---

## Authentication

Every request needs one of:

| Method | Header | Who uses it |
|--------|--------|-------------|
| API key | `X-API-Key: hiva-org-<key>` | Org admins, service accounts |
| Bearer JWT | `Authorization: Bearer <RS256-token>` | User sessions |

Role tiers referenced in this guide:
- `org_member` — can read and query
- `org_admin` — can create / delete / patch connections

All auth failures return `401`. Insufficient role returns `403`.

---

## Part 1 — Org Database Connections (MySQL · PostgreSQL · MongoDB)

### 1.1 List connections

```
GET /api/v1/agency/connections
```

Required role: `org_member`

Returns all non-revoked connections. Credentials are masked; host/db/user show
only the first 3 characters followed by `***`.

**Response** `200 OrgConnectionOut[]`

```jsonc
[
  {
    "id": "f9124be8-...",
    "display_name": "Production MySQL",
    "db_type": "mysql",          // "mysql" | "postgresql" | "mongodb"
    "host_masked": "10.0.*.*",
    "port": 3306,
    "database_name_masked": "hip***",
    "username_masked": "adm***",
    "password_set": true,
    "ssl_mode": "require",       // "disable" | "require" | "verify-full"
    "is_primary": true,
    "status": "active",          // "active" | "testing" | "error" | "revoked"
    "last_tested_at": "2026-05-06T09:10:14Z",
    "last_test_error": null,
    "schema_snapshot_at": "2026-05-06T09:11:47Z",
    "created_at": "2026-05-06T09:08:01Z",
    "updated_at": "2026-05-06T09:10:14Z"
  }
]
```

---

### 1.2 Create connection

```
POST /api/v1/agency/connections
```

Required role: `org_admin`  
Limit: 3 active connections per org (returns `409` when exceeded).

**Request body**

```jsonc
{
  "display_name": "Production MySQL",  // required, 1–255 chars
  "db_type": "mysql",                  // "mysql" | "postgresql" | "mongodb"
  "host": "10.0.1.5",                  // hostname or IP, no scheme
  "port": 3306,                        // 1–65535
  "database_name": "hiva_prod",
  "username": "hiva_ro",
  "password": "s3cr3t",
  "ssl_mode": "require",               // default "require"
  "ssl_ca_cert": null,                 // PEM string, optional
  "extra_options": null,               // arbitrary JSON, optional
  "is_primary": false                  // if true, auto-selected by chat
}
```

The host validator strips any scheme prefix (`https://`, `mysql://`,
`mongodb://`, etc.) so the frontend may pass raw URLs and it will be cleaned.

On success, a connectivity test runs automatically. The row is persisted even
if the test fails so the admin can retry without re-entering credentials.

**Response** `201 CreateConnectionResponse`

```jsonc
{
  "connection": { /* OrgConnectionOut — same shape as list item */ }
}
```

**Errors**

| Code | Meaning |
|------|---------|
| 409 | Connection limit reached (3 max) |
| 422 | Validation error (bad port, empty field, etc.) |

---

### 1.3 Get single connection

```
GET /api/v1/agency/connections/{conn_id}
```

Required role: `org_member`  
Returns the same `OrgConnectionOut` shape with credentials masked.

---

### 1.4 Update connection

```
PATCH /api/v1/agency/connections/{conn_id}
```

Required role: `org_admin`  
All fields optional. Only send what changed.

```jsonc
{
  "display_name": "Renamed Connection",  // optional
  "password": "newpass",                 // triggers full credential re-encryption
  "ssl_mode": "verify-full",             // optional
  "ssl_ca_cert": "-----BEGIN...",        // optional PEM
  "extra_options": {"connect_timeout": 5},
  "is_primary": true                     // promote to primary
}
```

If `password` is included, all credentials are re-encrypted with a fresh key
and the connection pool is evicted so the next query picks up new creds.

**Response** `200 OrgConnectionOut`

---

### 1.5 Delete connection

```
DELETE /api/v1/agency/connections/{conn_id}
```

Required role: `org_admin`  
**Response** `204 No Content`

---

### 1.6 Test before creating

```
POST /api/v1/agency/connections/test
```

Required role: `org_admin`  
Test credentials without saving anything. Credentials are used in memory only.

**Request body** — same fields as create, minus `display_name`, `ssl_ca_cert`,
`extra_options`, `is_primary`.

**Response** `200 TestResult`

```jsonc
{
  "success": true,
  "latency_ms": 42,
  "message": "Connected",
  "server_version": "8.0.32",   // null for MongoDB
  "tables_count": 47            // table/collection count
}
```

---

### 1.7 Test existing connection

```
POST /api/v1/agency/connections/{conn_id}/test
```

Required role: `org_admin`  
Retests a saved connection. Updates `status`, `last_tested_at`, `last_test_error`.

**Response** `200 TestResult` (same shape as above)

---

### 1.8 Refresh schema

```
POST /api/v1/agency/connections/{conn_id}/refresh-schema
```

Required role: `org_member`  
Crawls the database schema (INFORMATION_SCHEMA for SQL, 100-document sample
for MongoDB) and caches the result for 4 hours.

Only works when `status == "active"` — returns `409` otherwise.

**Response** `200 SchemaResponse`

```jsonc
{
  "connection_id": "f9124be8-...",
  "schema_data": {
    "db_type": "mongodb",
    "database": "hiva_test",
    "total_tables": 2,
    "included_tables": 2,      // capped at 200 for large DBs
    "captured_at": "2026-05-06T09:11:47Z",
    "tables": [
      {
        "name": "claims",
        "estimated_rows": 5000,
        "columns": [
          { "name": "patient_id", "type": "string",  "nullable": true,  "key": "" },
          { "name": "amount",     "type": "integer", "nullable": true,  "key": "" },
          { "name": "status",     "type": "string",  "nullable": true,  "key": "" }
        ]
      }
    ],
    "_note": "Column types inferred from 100-document sample; not schema-enforced."
  },
  "cached": false,
  "captured_at": "2026-05-06T09:11:47Z",
  "expires_at": "2026-05-06T13:11:47Z"
}
```

`schema_data` is `null` when the cache is empty — call this endpoint to
populate it.

---

### 1.9 Get cached schema

```
GET /api/v1/agency/connections/{conn_id}/schema
```

Required role: `org_member`  
Returns the cached snapshot without hitting the org DB. When `cached: false`
and `schema_data: null`, the cache is empty or expired — call
`POST /refresh-schema` to repopulate.

**Response** `200 SchemaResponse` (same shape as above, `cached: true` when
data is present)

---

## Part 2 — Org DB Chat (NL → SQL / MQL)

### 2.1 Query

```
POST /api/v1/agency/chat/query
```

Required role: `org_member`  
Rate limit: 60 requests / org / hour (sliding window).  
Max rows returned: 1 000.

**Request body**

```jsonc
{
  "query": "How many approved claims per LGA this year?",  // required, 1–2000 chars
  "connection_id": "f9124be8-...",  // required (or set is_primary=true on one connection)
  "session_id": "abc-123",          // optional — omit to start a new session
  "narrate": true,                  // default true — include LLM narrative
  "include_debug": false            // default false — org_admin only; exposes raw SQL/MQL
}
```

`connection_id` can be omitted if exactly one connection has `is_primary: true`
for the org. If neither is true, the API returns `400`.

**Response** `200 ChatQueryOut`

```jsonc
{
  "success": true,
  "answer": "Ikeja leads with 1,240 approved claims...",  // null when narrate=false
  "data": [
    { "lga": "Ikeja",    "claim_count": 1240 },
    { "lga": "Surulere", "claim_count": 890  }
  ],
  "data_column_names": ["lga", "claim_count"],
  "sql_query": null,               // populated only when include_debug=true + org_admin
  "visualization_type": "bar_chart", // "bar_chart" | "line_chart" | "table" | "stat_card" | null
  "execution_ms": 847,
  "confidence": 0.95,              // 0.0–1.0
  "session_id": "abc-123",         // echo — save and resend for multi-turn
  "query_id": "14a73f08-...",      // UUID for the audit log entry
  "error": null,                   // non-null on failure (success=false)
  "row_count": 2
}
```

`visualization_type` hints:

| Value | When returned |
|-------|--------------|
| `"bar_chart"` | GROUP BY result with 2 columns |
| `"line_chart"` | 2-column result with a date column |
| `"stat_card"` | single COUNT value |
| `"table"` | 3+ columns or >10 rows |
| `null` | ambiguous shape |

**Rate-limit response headers** (always present)

```
X-RateLimit-Limit:     60
X-RateLimit-Remaining: 58
X-RateLimit-Reset:     3541    ← seconds until the window resets
```

When the limit is hit, `429` is returned with the same headers plus a `detail`
string.

**Error codes**

| Code | Meaning |
|------|---------|
| 400 | No connection_id and no primary configured |
| 429 | Rate limit exceeded |
| 502 | Pipeline execution error (DB unreachable, LLM timeout, etc.) |
| 503 | Platform database not configured |

---

## Part 3 — DHIS2 Connections

### 3.1 Create DHIS2 connection

```
POST /api/v1/portal/connection/dhis2
```

Required role: `org_admin`  
SSRF-protected: the URL must use `http` or `https`, must not target localhost or
private IPs.

**Request body**

```jsonc
{
  "display_name": "DHIS2 National",
  "dhis2_url": "https://play.dhis2.org/40",  // base URL, no trailing slash
  "username": "admin",
  "password": "district"
}
```

Connectivity is tested automatically on create.

**Response** `201 Dhis2ConnectionOut`

```jsonc
{
  "id": "d71c3a04-...",
  "org_id": "ee395da7-...",
  "display_name": "DHIS2 National",
  "dhis2_url": "https://play.dhis2.org/40",
  "status": "active",              // "active" | "error"
  "server_version": "2.40.3.1",
  "last_tested_at": "2026-05-06T09:00:00Z",
  "last_test_error": null,
  "created_at": "2026-05-06T09:00:00Z",
  "updated_at": "2026-05-06T09:00:00Z"
}
```

---

### 3.2 List DHIS2 connections

```
GET /api/v1/portal/connection/dhis2
```

Required role: `org_member`  
**Response** `200 Dhis2ConnectionOut[]`

---

### 3.3 Delete DHIS2 connection

```
DELETE /api/v1/portal/connection/dhis2/{conn_id}
```

Required role: `org_admin`  
Soft-delete (sets `status = "revoked"`).  
**Response** `204 No Content`

---

### 3.4 Retest existing DHIS2 connection

```
POST /api/v1/portal/connection/dhis2/{conn_id}/test
```

Required role: `org_admin`

**Response** `200 Dhis2TestResult`

```jsonc
{
  "success": true,
  "message": "Connected",
  "server_version": "2.40.3.1"
}
```

---

## Part 4 — DHIS2 Chat (NL → DHIS2 Analytics API)

### 4.1 Query

```
POST /api/v1/portal/chat/query
```

Required role: `org_member`  
Rate limit: same 60 req / org / hour window as org DB chat.

**Request body**

```jsonc
{
  "connection_id": "d71c3a04-...",  // required — DHIS2 connection UUID
  "query": "What were the total OPD visits by district last month?",
  "session_id": "xyz-456",          // optional — for multi-turn
  "narrate": true,
  "include_debug": false
}
```

`connection_id` is **always required** for DHIS2 (no primary-connection fallback).

**Response** `200 Dhis2ChatQueryOut`

Same shape as `ChatQueryOut` above. `sql_query` is always `null` (DHIS2 uses
its analytics API, not SQL).

```jsonc
{
  "success": true,
  "answer": "Total OPD visits were 48,230 across 36 districts...",
  "data": [
    { "district": "Lagos",  "opd_visits": 12400 },
    { "district": "Abuja",  "opd_visits": 5830  }
  ],
  "data_column_names": ["district", "opd_visits"],
  "sql_query": null,
  "visualization_type": "table",
  "execution_ms": 1240,
  "confidence": 0.9,
  "session_id": "xyz-456",
  "query_id": "a3bc1d02-...",
  "error": null,
  "row_count": 36
}
```

---

### 4.2 Get session context

```
GET /api/v1/portal/chat/session/{session_id}
```

Required role: `org_member`  
Returns the stored context for a session (last query, data element codes used,
row count). Sessions expire after 1 hour of inactivity.

**Response** `200`

```jsonc
{
  "session_id": "xyz-456",
  "status": "active",
  "org_id": "ee395da7-...",
  "connection_id": "d71c3a04-...",
  "last_query": "Total OPD visits by district last month",
  "last_query_id": "a3bc1d02-...",
  "last_dx_codes": ["OPD.VISITS"],
  "last_pe_codes": ["202504"],
  "row_count": 36,
  "updated_at": "2026-05-06T09:15:00Z"
}
```

Returns `404` if the session doesn't exist, has expired, or belongs to a
different org.

---

### 4.3 DHIS2 chat health check

```
GET /api/v1/portal/chat/health
```

Required role: `org_member`

```jsonc
{ "status": "ok", "service": "dhis2_chat", "available": true }
```

---

## Recommended Frontend Flow

### Setting up an org DB connection

```
1. POST /api/v1/agency/connections/test        ← validate creds before saving
2. POST /api/v1/agency/connections             ← create (auto-tests again)
3. PATCH /api/v1/agency/connections/{id}       ← set is_primary: true if desired
4. POST /api/v1/agency/connections/{id}/refresh-schema  ← populate schema cache
5. GET  /api/v1/agency/connections/{id}/schema ← display schema to user
```

### Setting up a DHIS2 connection

```
1. POST /api/v1/portal/connection/dhis2        ← create + auto-test
2. GET  /api/v1/portal/connection/dhis2        ← confirm active status
```

### Running a chat query (either type)

```
1. Load connections via list endpoint → let user pick one (or use is_primary)
2. POST /api/v1/agency/chat/query  or  POST /api/v1/portal/chat/query
3. If success=true:   render answer + data + visualization_type
4. If success=false:  show error field to user
5. Save session_id from response → send back in next turn for multi-turn chat
6. Watch X-RateLimit-Remaining; surface a warning when it drops below 5
```

---

## Error Response Shape

All 4xx/5xx responses follow FastAPI's default:

```jsonc
{
  "detail": "Human-readable error message"
}
```

Validation errors (`422`) return an array:

```jsonc
{
  "detail": [
    {
      "loc": ["body", "port"],
      "msg": "Input should be less than or equal to 65535",
      "type": "less_than_equal"
    }
  ]
}
```
