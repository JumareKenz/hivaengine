# HIVA Super Admin API — Reference

**Base URL:** `https://super-admin.hiva.chat` (production) | `http://localhost:8600` (local)  
**Docs UI:** `https://super-admin.hiva.chat/api/v1/admin/docs`  
**Service:** Port 8600 · systemd unit `hiva-super-admin`

---

## Authentication

All endpoints (except `POST /auth/login` and `POST /auth/refresh`) require:
```
Authorization: Bearer <access_token>
```

- **Access token** lifetime: 15 minutes (HS256 JWT)
- **Refresh token** lifetime: 7 days (HttpOnly `hiva_sa_refresh` cookie)
- Refresh tokens rotate on every use (refresh token rotation)
- Every request validates both the JWT signature and the live session row in DB (instant revocation)

### Rate Limiting

Auth endpoints are rate-limited to **10 requests/minute per IP** via Redis sliding window.

---

## Namespaces

| Prefix | Description |
|--------|-------------|
| `/api/v1/admin/auth` | Login, token refresh, session management, admin accounts |
| `/api/v1/admin/users` | Organization (health agency) CRUD |
| `/api/v1/admin/states` | Nigerian state deployment configurations |
| `/api/v1/admin/services` | systemd service health monitoring and restart |
| `/api/v1/admin/rag` | Qdrant collection and document management |
| `/api/v1/admin/analytics` | Aggregate platform usage metrics |
| `/api/v1/admin/audit` | Super admin action audit trail |
| `/api/v1/admin/settings` | Global platform configuration |
| `/api/v1/admin/languages` | Multilingual UI string management |
| `/api/v1/admin/channels` | WhatsApp channel configuration per state |
| `/api/v1/admin/alerts` | System health alerts |

---

## Auth endpoints `/api/v1/admin/auth`

### POST /auth/login
Login with email and password.

**Auth:** None required  
**Rate limit:** 10/min per IP

**Request:**
```json
{ "email": "admin@hiva.chat", "password": "StrongPass123!" }
```

**Response 200:**
```json
{
  "access_token": "eyJ...",
  "token_type": "bearer",
  "expires_in": 900
}
```
Sets `hiva_sa_refresh` HttpOnly cookie (7 days).

```bash
curl -X POST http://localhost:8600/api/v1/admin/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"superadmin@hiva.chat","password":"HivaSuperAdmin2026!"}'
```

---

### POST /auth/refresh
Rotate refresh token and issue new access token.

**Auth:** `hiva_sa_refresh` cookie  

**Response 200:** Same as login (new access token, new refresh cookie set)

```bash
curl -X POST http://localhost:8600/api/v1/admin/auth/refresh \
  -b "hiva_sa_refresh=<token>"
```

---

### POST /auth/logout
Revoke current session.

**Auth:** Bearer token + cookie

**Response 200:**
```json
{ "message": "Logged out" }
```

---

### GET /auth/me
Get current super admin profile.

**Auth:** Bearer token  

**Response 200:**
```json
{
  "id": "d3c52d4f-7013-47c1-9557-ee5c959d4ea2",
  "email": "superadmin@hiva.chat",
  "name": "HIVA Root Admin",
  "is_root": true,
  "last_login_at": "2026-04-17T21:05:59Z",
  "created_at": "2026-04-17T21:05:44Z"
}
```

---

### PATCH /auth/me/password
Change current admin's password. Revokes all sessions.

**Request:**
```json
{ "current_password": "oldpass", "new_password": "NewStrongPass123!" }
```

---

### GET /auth/admins
List all super admin accounts.

**Auth:** Bearer (any super admin)  
**Query params:** `page`, `page_size`

---

### POST /auth/admins *(root only)*
Create a new super admin account.

**Request:**
```json
{ "email": "ops@hiva.chat", "name": "Ops Admin", "password": "Str0ngPass!", "is_root": false }
```

---

### PATCH /auth/admins/{admin_id} *(root only)*
Update admin name or active status.

---

## Users (Organizations) `/api/v1/admin/users`

> "Users" in this context are state health agencies (organizations) that own chatbots.

### GET /users
List all organizations with filters.

**Query params:** `page`, `page_size`, `state_code`, `is_active`, `search`

**Response 200:**
```json
{
  "items": [
    {
      "id": "...",
      "name": "Osun HIIS",
      "slug": "osun-hiis",
      "state_code": "OSUN",
      "contact_email": "admin@osun.gov.ng",
      "is_active": true,
      "max_chatbots": 5,
      "org_role": "org_admin",
      "created_at": "...",
      "updated_at": "..."
    }
  ],
  "total": 27,
  "page": 1,
  "page_size": 20,
  "pages": 2
}
```

```bash
curl http://localhost:8600/api/v1/admin/users?state_code=OSUN \
  -H "Authorization: Bearer $TOKEN"
```

---

### GET /users/{org_id}
Detailed view: org + chatbot counts + 30-day conversation stats.

**Response 200:**
```json
{
  "id": "...",
  "name": "Osun HIIS",
  "chatbot_count": 3,
  "active_chatbot_count": 2,
  "conversation_count_30d": 54,
  "message_count_30d": 210,
  "api_key_count": 1,
  ...
}
```

---

### POST /users
Create organization.

**Request:**
```json
{
  "name": "Kano State Health",
  "state_code": "KANO",
  "contact_email": "admin@kano.gov.ng",
  "max_chatbots": 5
}
```

---

### PATCH /users/{org_id}
Update org name, email, state_code, is_active, max_chatbots.

---

### DELETE /users/{org_id}
Soft-deactivate organization (sets `is_active=false`).

---

### POST /users/{org_id}/activate
Reactivate a deactivated organization.

---

### POST /users/{org_id}/reset-api-key
Revoke all existing API keys and issue a new one.

**Response 200:**
```json
{
  "raw_key": "cp_xxxxxxxxxxxx",
  "prefix": "cp_xxxxxxx",
  "message": "Store this key securely — it will not be shown again."
}
```

---

### GET /users/{org_id}/activity
Daily conversation and message breakdown for the org.

**Query:** `days` (default 30, max 365)

---

## States `/api/v1/admin/states`

### GET /states
List all state deployments.

**Query:** `page`, `page_size`, `is_active`

---

### POST /states
Register a new state deployment.

**Request:**
```json
{
  "state_code": "KADUNA",
  "state_name": "Kaduna State",
  "whatsapp_number": "+2348012345678",
  "whatsapp_phone_number_id": "123456789",
  "feature_voice": false,
  "feature_triage": true,
  "feature_nl_to_sql": false,
  "feature_whatsapp": true,
  "feature_clinical_pph": false,
  "enabled_languages": ["en", "ha"],
  "extra_config": {"chatbot_slug": "kaduna-medichat"}
}
```

---

### GET /states/{state_code}
Get state deployment config.

---

### PATCH /states/{state_code}
Update state config fields.

---

### POST /states/{state_code}/features/{feature}
Toggle a specific feature for a state.

**Feature names:** `voice`, `triage`, `nl_to_sql`, `whatsapp`, `clinical_pph`

**Request:**
```json
{ "enabled": true }
```

```bash
curl -X POST http://localhost:8600/api/v1/admin/states/KADUNA/features/whatsapp \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"enabled": true}'
```

---

## Services `/api/v1/admin/services`

### GET /services
Health check all 5 HIVA services (systemd state + HTTP ping).

**Response 200:**
```json
{
  "services": [
    {
      "name": "hiva-main-rag",
      "display_name": "Main RAG Service",
      "port": 8000,
      "systemd_unit": "hiva-main-rag",
      "systemd_state": "active",
      "systemd_sub_state": "running",
      "http_healthy": true,
      "http_status_code": 200,
      "memory_mb": 412.3,
      "uptime_seconds": 3600
    }
  ],
  "all_healthy": true,
  "healthy_count": 4,
  "total_count": 5
}
```

```bash
curl http://localhost:8600/api/v1/admin/services -H "Authorization: Bearer $TOKEN"
```

---

### GET /services/{service_name}
Single service detailed status.

**Valid names:** `hiva-main-rag`, `hiva-admin-chat`, `hiva-chatbot-platform`, `hiva-voice`, `hiva-celery-worker`

---

### POST /services/{service_name}/restart
Restart a service via `systemctl restart`. Requires `"confirm": true`.

**Request:**
```json
{ "confirm": true, "reason": "Memory leak detected" }
```

**Response 200:**
```json
{ "service": "hiva-chatbot-platform", "restarted": true, "message": "Service restarted successfully" }
```

> ⚠️ All restarts are logged to the audit trail.

---

### GET /services/nginx/logs
Tail nginx access log.

**Query:** `lines` (default 100, max 1000)

---

## RAG `/api/v1/admin/rag`

### GET /rag/collections
List all Qdrant collections with point counts.

**Response 200:**
```json
{
  "collections": [
    {
      "name": "zamfara_clinical",
      "point_count": 1842,
      "vector_size": 384,
      "distance": "Cosine",
      "status": "green"
    }
  ],
  "total": 13
}
```

---

### GET /rag/collections/{collection_name}
Single collection info.

---

### POST /rag/collections
Create a new Qdrant collection.

**Request:**
```json
{ "name": "kano_clinical", "vector_size": 384, "distance": "Cosine" }
```

---

### DELETE /rag/collections/{collection_name}
Delete entire collection (irreversible). Logged to audit.

---

### POST /rag/collections/{collection_name}/upload
Upload and embed a document into a collection.

**Multipart form:** `file` (PDF, TXT, DOCX), `chunk_size` (default 1000), `chunk_overlap` (default 150)

```bash
curl -X POST http://localhost:8600/api/v1/admin/rag/collections/zamfara_clinical/upload \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@/path/to/clinical_guidelines.pdf"
```

**Response 200:**
```json
{
  "collection": "zamfara_clinical",
  "points_added": 47,
  "filename": "clinical_guidelines.pdf",
  "message": "Embedded 47 chunks into collection 'zamfara_clinical'"
}
```

---

### DELETE /rag/collections/{collection_name}/points
Delete specific points by ID.

**Request:**
```json
{ "point_ids": ["uuid1", "uuid2"] }
```

---

### POST /rag/collections/{collection_name}/search
Semantic search a collection.

**Request:**
```json
{ "query": "malaria treatment protocol", "limit": 5, "score_threshold": 0.5 }
```

---

## Analytics `/api/v1/admin/analytics`

### GET /analytics/overview
Platform-wide stats for a time period.

**Query:** `days` (default 30, max 365)

**Response 200:**
```json
{
  "period_days": 30,
  "total_conversations": 235,
  "total_messages": 682,
  "total_organizations": 27,
  "active_organizations": 27,
  "total_chatbots": 17,
  "active_chatbots": 8,
  "avg_satisfaction": null,
  "avg_response_time_ms": 280.5,
  "channel_breakdown": {"web": 101, "whatsapp": 62, "voice": 71},
  "state_breakdown": {"OSUN": 54, "ZAMFARA": 26, "KOGI": 20}
}
```

---

### GET /analytics/queries/daily
Daily conversation and message counts.

**Query:** `days` (default 30, max 365)

---

### GET /analytics/top-queries
Most frequent user queries.

**Query:** `days` (default 7), `limit` (default 20, max 100)

---

### GET /analytics/channels
Channel breakdown (web / whatsapp / voice).

---

### GET /analytics/response-times
Response time percentiles (p50, p95) and fast/slow percentages.

---

### GET /analytics/by-state
Per-state conversation and organization counts.

---

## Audit `/api/v1/admin/audit`

All super admin actions are logged. The audit trail is append-only.

### GET /audit
Searchable audit log.

**Query params:**
- `page`, `page_size` (max 200)
- `admin_email` — filter by who performed the action
- `action` — e.g. `CREATE_ORG`, `RESTART_SERVICE`, `DELETE_QDRANT_COLLECTION`
- `resource_type` — e.g. `organization`, `service`, `rag_collection`
- `success` — `true` | `false`
- `from_date`, `to_date` — ISO 8601 datetime range

```bash
curl "http://localhost:8600/api/v1/admin/audit?action=RESTART_SERVICE&page_size=10" \
  -H "Authorization: Bearer $TOKEN"
```

---

### GET /audit/export
Export audit log as CSV.

**Query:** `from_date`, `to_date`  
**Response:** `text/csv` attachment

```bash
curl "http://localhost:8600/api/v1/admin/audit/export?from_date=2026-04-01" \
  -H "Authorization: Bearer $TOKEN" -o audit_export.csv
```

---

### GET /audit/{log_id}
Single audit log entry by UUID.

---

## Settings `/api/v1/admin/settings`

### GET /settings
List all platform settings.

**Query:** `search` (key substring filter)

**Default settings seeded at startup:**

| Key | Default | Type | Description |
|-----|---------|------|-------------|
| `llm.rag_model` | `google/gemini-3.1-flash-lite-preview` | string | RAG LLM model |
| `llm.admin_model` | `Qwen/Qwen2.5-7B-Instruct` | string | NL-to-SQL model |
| `llm.triage_model` | `google/gemini-3.1-flash-lite-preview` | string | Triage model |
| `llm.voice_model` | `openai/whisper-large-v3-turbo` | string | STT model |
| `rag.min_confidence` | `0.5` | number | Min RAG confidence |
| `rag.top_k` | `7` | number | Chunks per query |
| `platform.maintenance_mode` | `false` | boolean | Global maintenance |
| `platform.whatsapp_enabled` | `true` | boolean | WhatsApp toggle |
| `platform.voice_enabled` | `true` | boolean | Voice toggle |
| `platform.max_message_length` | `2000` | number | Max message chars |

---

### GET /settings/{key}
Get a single setting by key. Supports dotted paths.

---

### PUT /settings/{key}
Create or update a setting.

**Request:**
```json
{ "value": "claude-3-haiku-20240307", "value_type": "string", "description": "RAG LLM model override" }
```

```bash
curl -X PUT http://localhost:8600/api/v1/admin/settings/llm.rag_model \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"value": "claude-3-haiku-20240307", "value_type": "string"}'
```

> Changes are logged to audit. The services themselves read env vars — settings here are the source of truth for frontend display; restart the relevant service after changing a model key.

---

## Languages `/api/v1/admin/languages`

**Supported language codes:** `en`, `ha`, `yo`, `ig`, `pcm`

### GET /languages
List all languages with string counts and last update.

---

### GET /languages/{lang_code}/content
List translated strings for a language.

**Query:** `page`, `page_size` (max 500), `search`

---

### PUT /languages/{lang_code}/content
Bulk upsert translated strings.

**Request:**
```json
{
  "strings": {
    "welcome_message": "Sannu! Yaya zan iya taimaka maka yau?",
    "error_fallback": "Yi hakuri, ban samu amsa ba.",
    "loading": "Ana aiki..."
  }
}
```

---

### DELETE /languages/{lang_code}/content/{string_key}
Delete a single translated string.

---

## Channels `/api/v1/admin/channels`

### GET /channels/whatsapp
List WhatsApp configuration for all registered states.

---

### GET /channels/whatsapp/{state_code}
Get WhatsApp config for a specific state.

---

### PUT /channels/whatsapp/{state_code}
Update WhatsApp configuration for a state.

**Request:**
```json
{
  "whatsapp_number": "+2348012345678",
  "whatsapp_phone_number_id": "123456789012345",
  "feature_whatsapp": true
}
```

---

### POST /channels/whatsapp/{state_code}/test
Send a test WhatsApp message via Port 8400.

**Request:**
```json
{ "recipient_number": "+2348098765432", "message": "HIVA test message" }
```

---

## Alerts `/api/v1/admin/alerts`

### GET /alerts
List active (or all) system alerts.

**Query:** `severity` (`critical|warning|info`), `service`, `is_resolved` (default `false`), `page`, `page_size`

---

### POST /alerts
Create a system alert.

**Request:**
```json
{
  "severity": "warning",
  "service": "hiva-chatbot-platform",
  "title": "High memory usage",
  "message": "Memory usage at 85% on chatbot platform",
  "details": {"memory_mb": 1450, "threshold_mb": 1700}
}
```

---

### GET /alerts/{alert_id}
Get single alert.

---

### PATCH /alerts/{alert_id}/resolve
Mark alert as resolved.

**Request:**
```json
{ "resolution_note": "Restarted service, memory normalized" }
```

---

### DELETE /alerts/{alert_id}
Delete an alert.

---

## Error Responses

| Status | Meaning |
|--------|---------|
| `400` | Bad request / validation error |
| `401` | Missing or invalid Bearer token |
| `403` | Account inactive or insufficient role |
| `404` | Resource not found |
| `409` | Conflict (duplicate key, etc.) |
| `429` | Rate limit exceeded (auth endpoints) |
| `500` | Internal server error |

All error responses:
```json
{ "detail": "Human-readable error message" }
```

---

## Setup & Operations

### First-time setup

```bash
cd /opt/hiva/services/ai/super_admin

# 1. Set JWT secret in .env (already done with generated key)
grep SUPER_ADMIN_JWT_SECRET .env

# 2. Run migrations
DATABASE_URL_SYNC=postgresql://hiva:hiva_secret@localhost:5432/chatbot_platform \
  python scripts/seed_super_admin.py \
  --email superadmin@hiva.chat \
  --name "HIVA Root Admin" \
  --password "<StrongPassword>"

# 3. Enable and start service
systemctl enable hiva-super-admin
systemctl start hiva-super-admin

# 4. Verify
systemctl status hiva-super-admin
curl http://localhost:8600/api/v1/admin/docs
```

### Service management

```bash
# View logs
journalctl -u hiva-super-admin -f

# Restart
systemctl restart hiva-super-admin

# View all running HIVA services
systemctl list-units "hiva-*" --no-legend
```

### IP Allowlisting

Set `ALLOWED_IPS` in `.env` to restrict access:
```
ALLOWED_IPS=10.0.0.0/8,203.0.113.50
```

Leave empty to allow all (only for development).

### Security notes

- Access tokens expire in 15 minutes. Clients must use the refresh cookie to obtain new tokens.
- Refresh tokens rotate on every use. A stolen token is unusable after the legitimate client refreshes.
- Logging out revokes the session immediately; the next access token use will fail.
- The super admin DB tables (`super_admins`, `super_admin_*`) are isolated from the org-level tables.
- All admin actions write to `super_admin_audit_logs`. Production SHOULD REVOKE `UPDATE`/`DELETE` on that table from the app DB user.
- Set `ALLOWED_IPS` in production to restrict access to the super admin API.
