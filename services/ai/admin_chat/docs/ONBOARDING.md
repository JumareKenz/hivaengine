# Platform Onboarding Guide

## Prerequisites

1. **Service running** on port `8001` with:
   - `PLATFORM_DB_URL` — PostgreSQL DSN for metadata DB
   - `PLATFORM_MASTER_KEY` — 32+ byte secret for org registration
   - `OPENROUTER_API_KEY` or `GROQ_API_KEY` — LLM backend
2. **Redis** — optional but strongly recommended for caching & rate limiting
3. **Vault** — optional; HKDF-SHA256 local fallback works if Vault is unavailable

## Step 1: Register Your Organisation

Use the master key to create an org. You receive a one-time API key.

```bash
curl -X POST https://api.hiva.chat/api/v2/platform/orgs \
  -H "Content-Type: application/json" \
  -H "X-Master-Key: $PLATFORM_MASTER_KEY" \
  -d '{
    "org_name": "Lagos General Hospital",
    "tier": "enterprise",
    "contact_email": "it@lagoshospital.ng"
  }'
```

**Store the `api_key_raw` securely.** It is shown exactly once.

## Step 2: Register a Database Connection

Use the existing agency connections API (v1) — it is fully compatible with the new platform API keys.

```bash
curl -X POST https://api.hiva.chat/api/v1/agency/connections \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <RS256_JWT_OR_X-API-Key>" \
  -d '{
    "display_name": "Production HIS",
    "db_type": "postgresql",
    "host": "db.lagoshospital.internal",
    "port": 5432,
    "database_name": "hospital_analytics",
    "username": "readonly_user",
    "password": "...",
    "is_primary": true
  }'
```

> **Security note:** Credentials are AES-256-GCM encrypted field-by-field before touching disk. The plaintext password is never logged.

## Step 3: Test the Connection

```bash
curl -X POST https://api.hiva.chat/api/v1/agency/connections/test \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-org-api-key>" \
  -d '{
    "db_type": "postgresql",
    "host": "db.lagoshospital.internal",
    "port": 5432,
    "database_name": "hospital_analytics",
    "username": "readonly_user",
    "password": "..."
  }'
```

Expected:
```json
{"success": true, "latency_ms": 45, "server_version": "PostgreSQL 15.4", "tables_count": 47}
```

## Step 4: Run Your First NL Query

```bash
curl -X POST https://api.hiva.chat/api/v2/platform/query \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-org-api-key>" \
  -d '{
    "query": "How many admissions this month?",
    "narrate": true,
    "max_rows": 100
  }'
```

If the schema has not been crawled yet, you will receive:
```json
{
  "success": false,
  "error": "Schema not available",
  "answer": "Your database schema is still being indexed — this usually takes a few seconds on first use. Please try your question again in a moment."
}
```

Wait 10–30 seconds and retry. The background crawl worker (triggered automatically) will populate `org_schema_cache`.

## Step 5: List Connections & Verify Health

```bash
curl -H "X-API-Key: <your-org-api-key>" \
     https://api.hiva.chat/api/v2/platform/connections
```

## FAQ

**Q: Can I use multiple databases per org?**  
A: Yes. Set `is_primary: true` on one; others are selectable via `connection_id` in `/platform/query`.

**Q: What database types are supported?**  
A: MySQL, PostgreSQL. MongoDB schema discovery exists but SQL generation is not yet implemented for document stores.

**Q: How do I rotate my API key?**  
A: Use `POST /api/v1/admin/orgs/{org_id}/api-keys` (admin endpoint) to create a new key, then revoke the old one.

**Q: Is the generated SQL ever shown to end users?**  
A: No — unless the caller has `org_admin` or `platform_admin` role AND sends `include_debug: true` on the v1 agency chat endpoint. Platform API (`/api/v2/platform/query`) never exposes raw SQL.

**Q: What happens if Groq / OpenRouter is down?**  
A: The v2 state endpoints have a circuit-breaker + degradation strategy (cached patterns → apology). The universal engine will return a clear error message in `error` and set `success: false`.

**Q: Can I use this for non-healthcare schemas?**  
A: Yes — the universal engine is domain-agnostic. Intent classification defaults to "other" for unfamiliar table names, and the DDL prompt describes whatever schema is discovered.

---

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---------|--------------|-----|
| `503 Platform database unavailable` | `PLATFORM_DB_URL` not set | Check `.env` |
| `401 Invalid or revoked API key` | Key typo / revoked | Re-register org (new key) or use admin endpoint to create key |
| `No primary database is configured` | No connection with `is_primary=true` | Register a connection and set `is_primary: true` |
| `Schema not available` | First-use cold start | Retry in 15–30 seconds; background crawl runs automatically |
| `SQL rejected by safety gate` | LLM generated non-SELECT | Retry with more specific phrasing; check `error` field |
| `Query execution failed: ConnectionError` | DB unreachable / credentials wrong | Test connection via `/api/v1/agency/connections/test` |
