# HIVA Platform - Production Endpoints Documentation

**Version:** 4.0.0 (Post-Migration)  
**Last Updated:** 2026-02-17  
**Status:** Production Ready

---

## Executive Summary

This document provides a comprehensive reference of all production endpoints across the HIVA healthcare AI platform following the successful 5-phase migration. All state-specific chatbots have been migrated to the multi-tenant Chatbot Platform (:8400), while the Main RAG service (:8000) now exclusively handles Provider RAG and Clinical PPH queries.

---

## Service Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                           HIVA PLATFORM ARCHITECTURE                         │
├─────────────────────────────────────────────────────────────────────────────┤
│  Port 8000                    Port 8400                     Port 8001       │
│  ┌──────────────┐            ┌──────────────┐              ┌──────────────┐ │
│  │  MAIN RAG    │            │   CHATBOT    │              │ ADMIN CHAT   │ │
│  │  (Provider   │            │  PLATFORM    │              │  (NL-to-SQL) │ │
│  │   + Clinical │            │(Multi-tenant)│              │              │ │
│  │   PPH only)  │            │              │              │              │ │
│  └──────────────┘            └──────────────┘              └──────────────┘ │
│                                                                              │
│  Port 8003                    Port 6333                     Port 5432       │
│  ┌──────────────┐            ┌──────────────┐              ┌──────────────┐ │
│  │CLAIMS DCAL   │            │   QDRANT     │              │ POSTGRESQL   │ │
│  │(Claims Auto) │            │ (Vector DB)  │              │  (Shared)    │ │
│  └──────────────┘            └──────────────┘              └──────────────┘ │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## Table of Contents

1. [Main RAG Service (:8000)](#1-main-rag-service-8000)
2. [Chatbot Platform (:8400)](#2-chatbot-platform-8400)
3. [Admin Chat Service (:8001)](#3-admin-chat-service-8001)
4. [Claims DCAL Service (:8300)](#4-claims-dcal-service-8300)
5. [Infrastructure Endpoints](#5-infrastructure-endpoints)
6. [Authentication Reference](#6-authentication-reference)
7. [Multi-Tenant State Examples](#7-multi-tenant-state-examples)

---

## 1. Main RAG Service (:8000)

**Service Version:** 4.0.0  
**Description:** Provider RAG + Clinical PPH only (state chatbots migrated to :8400)

### 1.1 Core Endpoints

| Endpoint | Method | Description | Auth Required | Expected Response |
|----------|--------|-------------|---------------|-------------------|
| `/` | GET | Service root/index | No | `{"message": "HIVA Provider RAG is live"}` |
| `/health` | GET | Health check | No | `{"status": "healthy", "service": "provider-rag", "version": "4.0.0"}` |
| `/docs` | GET | OpenAPI documentation | No | Swagger UI HTML |
| `/openapi.json` | GET | OpenAPI schema | No | JSON schema |

### 1.2 Provider RAG Endpoints

| Endpoint | Method | Description | Auth Required | Expected Response |
|----------|--------|-------------|---------------|-------------------|
| `/api/v1/providers/ask` | POST | Query Provider KB | No* | `{"answer": "...", "confidence": "high", "is_grounded": true}` |
| `/api/v1/providers/stream` | POST | Streaming query (compat) | No* | Same as /ask (JSON) |
| `/api/v1/providers/health` | GET | Provider RAG health | No | `{"status": "healthy", "collection_count": N}` |
| `/api/v1/providers/ingest` | POST | Trigger KB ingestion | Yes (Admin) | `{"status": "success", "total_entries": N}` |
| `/api/v1/providers` | POST | Backward compat query | No* | Legacy format response |

**Request Body for /ask:**
```json
{
  "query": "What providers are in Lagos?",
  "session_id": "optional-session-id",
  "top_k": 5
}
```

**Response Schema:**
```json
{
  "answer": "string",
  "confidence": "high|medium|low|none",
  "confidence_score": 0.0-1.0,
  "is_grounded": true,
  "is_refusal": false,
  "session_id": "uuid",
  "citations": [...],
  "processing_time_ms": 123,
  "kb_id": "providers",
  "kb_name": "Providers"
}
```

### 1.3 Clinical PPH Endpoints

| Endpoint | Method | Description | Auth Required | Expected Response |
|----------|--------|-------------|---------------|-------------------|
| `/api/v1/clinical-pph/ask` | POST | Query Clinical PPH KB | No* | Clinical response with citations |
| `/api/v1/clinical-pph/stream` | POST | Streaming query (compat) | No* | Same as /ask |
| `/api/v1/clinical-pph/health` | GET | Clinical PPH health | No | `{"status": "healthy", "collection_count": N}` |

**Request Body:**
```json
{
  "query": "What is postpartum hemorrhage?",
  "session_id": "optional-session-id",
  "top_k": 5
}
```

### 1.4 Legacy Chat Endpoints

| Endpoint | Method | Description | Auth Required | Expected Response |
|----------|--------|-------------|---------------|-------------------|
| `/api/chat` | POST | Legacy chat endpoint | No* | `{"answer": "...", "session_id": "..."}` |
| `/api/v1/stream` | POST | Legacy streaming | No* | Same format |

### 1.5 Deprecated Endpoints (Return 404)

| Endpoint | Status | Notes |
|----------|--------|-------|
| `/api/v1/states/{state}/query` | 404 | Migrated to :8400 |
| `/api/v1/states/{state}/chat` | 404 | Migrated to :8400 |
| `/api/v1/states/{state}/health` | 404 | Migrated to :8400 |

*States: osun, zamfara, abuja, kano, kaduna, kogi, rivers, sokoto, adamawa*

---

## 2. Chatbot Platform (:8400)

**Service Version:** 1.0.0  
**Description:** Multi-tenant chatbot lifecycle management with RAG-powered Q&A

### 2.1 Core Endpoints

| Endpoint | Method | Description | Auth Required | Expected Response |
|----------|--------|-------------|---------------|-------------------|
| `/` | GET | Service root | No | `{"service": "HIVA Chatbot Platform", "version": "1.0.0"}` |
| `/api/v1/health` | GET | Health check | No | `{"status": "healthy", "database": "connected"}` |
| `/docs` | GET | API documentation | No | Swagger UI |

### 2.2 Organization Management (Platform Admin)

**Authentication:** Platform Admin Key (X-Platform-Key header)

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/organizations` | POST | Create organization | `OrganizationResponse` (201) |
| `/api/v1/organizations` | GET | List all organizations | `PaginatedResponse[OrganizationResponse]` |
| `/api/v1/organizations/{org_id}` | GET | Get organization | `OrganizationResponse` |
| `/api/v1/organizations/{org_id}` | PATCH | Update organization | `OrganizationResponse` |
| `/api/v1/organizations/{org_id}` | DELETE | Deactivate organization | 204 No Content |

**Organization Schema:**
```json
{
  "id": "uuid",
  "name": "Osun State Health Insurance",
  "slug": "osun",
  "state_code": "OS",
  "contact_email": "admin@osun.gov.ng",
  "max_chatbots": 5,
  "is_active": true,
  "created_at": "2026-02-17T00:00:00Z"
}
```

### 2.3 API Key Management (Platform Admin)

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/organizations/{org_id}/api-keys` | POST | Create API key | `ApiKeyCreatedResponse` (201) |
| `/api/v1/organizations/{org_id}/api-keys` | GET | List API keys | `list[ApiKeyResponse]` |
| `/api/v1/organizations/{org_id}/api-keys/{key_id}` | DELETE | Revoke API key | 204 No Content |

**Create API Key Request:**
```json
{
  "label": "Production API Key",
  "expires_in_days": 365
}
```

**Create API Key Response:**
```json
{
  "id": "uuid",
  "key_prefix": "hiva_abc",
  "label": "Production API Key",
  "is_active": true,
  "expires_at": "2027-02-17T00:00:00Z",
  "last_used_at": null,
  "created_at": "2026-02-17T00:00:00Z",
  "raw_key": "hiva_abc_xxxxxxxxxxxx"  // Only shown once!
}
```

### 2.4 Chatbot Management (Org Admin)

**Authentication:** Organization API Key (X-API-Key header)

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/chatbots` | POST | Create chatbot | `ChatbotResponse` (201) |
| `/api/v1/chatbots` | GET | List chatbots | `PaginatedResponse[ChatbotResponse]` |
| `/api/v1/chatbots/{chatbot_id}` | GET | Get chatbot | `ChatbotResponse` |
| `/api/v1/chatbots/{chatbot_id}` | PATCH | Update chatbot | `ChatbotResponse` |
| `/api/v1/chatbots/{chatbot_id}` | DELETE | Archive chatbot | 204 No Content |
| `/api/v1/chatbots/{chatbot_id}/activate` | POST | Activate chatbot | `ChatbotResponse` |
| `/api/v1/chatbots/{chatbot_id}/pause` | POST | Pause chatbot | `ChatbotResponse` |
| `/api/v1/chatbots/{chatbot_id}/archive` | POST | Archive chatbot | `ChatbotResponse` |

**Create Chatbot Request:**
```json
{
  "name": "Osun Health Assistant",
  "system_prompt": "You are a helpful assistant...",
  "welcome_message": "Hello! How can I help you today?",
  "fallback_message": "I'm not sure about that...",
  "brand_color": "#2563eb",
  "temperature": 0.1,
  "top_k": 7,
  "min_confidence": 0.5,
  "enable_citations": true,
  "enable_grounding": true,
  "strict_domain": true,
  "domain_keywords": ["health", "insurance", "osun"]
}
```

### 2.5 Document Management (Org Admin)

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/chatbots/{chatbot_id}/documents` | POST | Upload document | `DocumentResponse` (201) |
| `/api/v1/chatbots/{chatbot_id}/documents` | GET | List documents | `PaginatedResponse[DocumentResponse]` |
| `/api/v1/chatbots/{chatbot_id}/documents/{doc_id}` | GET | Get document | `DocumentResponse` |
| `/api/v1/chatbots/{chatbot_id}/documents/{doc_id}` | DELETE | Delete document | 204 No Content |
| `/api/v1/chatbots/{chatbot_id}/documents/{doc_id}/reprocess` | POST | Reprocess document | `DocumentResponse` |

**Supported File Types:**
- `application/pdf` - PDF documents
- `text/plain` - Text files
- `application/vnd.openxmlformats-officedocument.wordprocessingml.document` - DOCX
- `text/markdown` - Markdown files

### 2.6 Conversation Management (Org Admin)

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/chatbots/{chatbot_id}/conversations` | GET | List conversations | `PaginatedResponse[ConversationResponse]` |
| `/api/v1/chatbots/{chatbot_id}/conversations/{conv_id}` | GET | Get conversation | `ConversationDetailResponse` |
| `/api/v1/chatbots/{chatbot_id}/conversations/{conv_id}/rate` | POST | Rate conversation | `{"status": "ok"}` |

### 2.7 Public Chat Endpoints (No Auth)

**Note:** These endpoints are publicly accessible and identified by chatbot slug.

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/chat/{slug}/config` | GET | Get chatbot config | `ChatbotPublicConfig` |
| `/api/v1/chat/{slug}/conversations` | POST | Start conversation | `{"conversation_id": "...", "welcome_message": "..."}` |
| `/api/v1/chat/{slug}` | POST | Send message | `ChatResponse` |
| `/api/v1/chat/{slug}/ws` | WS | WebSocket streaming | WebSocket messages |

**Chat Request:**
```json
{
  "message": "What providers are in Osun?",
  "conversation_id": "optional-uuid",
  "external_user_id": "user-123",
  "channel": "web"
}
```

**Chat Response:**
```json
{
  "conversation_id": "uuid",
  "message_id": "uuid",
  "answer": "In Osun State, you can find providers...",
  "confidence_level": "high",
  "confidence_score": 0.85,
  "is_grounded": true,
  "citations": [...],
  "retrieval_time_ms": 150,
  "generation_time_ms": 800
}
```

### 2.8 Widget Embed Endpoints (Public)

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/widget/{slug}/embed.js` | GET | JavaScript embed code | `application/javascript` |
| `/api/v1/widget/{slug}/config.json` | GET | Widget configuration | JSON config |

### 2.9 Analytics Endpoints (Org Admin)

| Endpoint | Method | Description | Expected Response |
|----------|--------|-------------|-------------------|
| `/api/v1/analytics/chatbots/{chatbot_id}/summary` | GET | Chatbot summary stats | Analytics summary |
| `/api/v1/analytics/chatbots/{chatbot_id}/topics` | GET | Topic clusters | Topic list |
| `/api/v1/analytics/chatbots/{chatbot_id}/gaps` | GET | Knowledge gaps | Gap list |

Query Parameters:
- `days`: Number of days to analyze (1-365, default: 30)
- `limit`: Maximum results for gaps (1-100, default: 20)

---

## 3. Admin Chat Service (:8001)

**Service:** Natural Language to SQL Analytics  
**Description:** Internal staff analytics using NL-to-SQL

### 3.1 Core Endpoints

| Endpoint | Method | Description | Auth Required | Expected Response |
|----------|--------|-------------|---------------|-------------------|
| `/` | GET | Service root | No | Service info |
| `/health` | GET | Health check | No | Health status |

### 3.2 Admin API Endpoints

**Note:** Detailed routes depend on `app/api/v1/admin.py` router.

| Endpoint | Method | Description | Auth Required |
|----------|--------|-------------|---------------|
| `/api/v1/query` | POST | NL-to-SQL query | Yes (Admin API Key) |
| `/api/v1/schema` | GET | Database schema | Yes (Admin API Key) |
| `/api/v1/states` | GET | List configured states | Yes (Admin API Key) |

---

## 4. Claims DCAL Service (:8300)

**Service:** Deterministic Claims Automation  
**Description:** ML-powered claims processing with human-in-the-loop

### 4.1 Core Endpoints

| Endpoint | Method | Description | Auth Required | Expected Response |
|----------|--------|-------------|---------------|-------------------|
| `/` | GET | Service info | No | Service metadata |
| `/health` | GET | Health check | No | Health status |
| `/api/info` | GET | API information | No | Endpoints list |

### 4.2 Claims Management

| Endpoint | Method | Description | Auth Required |
|----------|--------|-------------|---------------|
| `/api/claims` | GET | List claims | Yes (JWT) |
| `/api/claims` | POST | Submit claim | Yes (JWT) |
| `/api/claims/{claim_id}` | GET | Get claim | Yes (JWT) |
| `/api/claims/{claim_id}/process` | POST | Process claim | Yes (JWT) |

### 4.3 Queue Management

| Endpoint | Method | Description | Auth Required |
|----------|--------|-------------|---------------|
| `/api/queues` | GET | List queues | Yes (JWT) |
| `/api/queues/{queue_id}/claims` | GET | Queue claims | Yes (JWT) |

### 4.4 Decision Management

| Endpoint | Method | Description | Auth Required |
|----------|--------|-------------|---------------|
| `/api/decisions` | GET | List decisions | Yes (JWT) |
| `/api/decisions/{decision_id}` | POST | Make decision | Yes (JWT) |

### 4.5 Audit

| Endpoint | Method | Description | Auth Required |
|----------|--------|-------------|---------------|
| `/api/audit/logs` | GET | Audit logs | Yes (JWT + Admin) |
| `/api/audit/claims/{claim_id}` | GET | Claim audit trail | Yes (JWT) |

---

## 5. Infrastructure Endpoints

### 5.1 Qdrant Vector Database (:6333)

| Endpoint | Method | Description | Auth Required |
|----------|--------|-------------|---------------|
| `/healthz` | GET | Health check | No |
| `/collections` | GET | List collections | No (API key if set) |
| `/collections/{name}` | GET | Collection info | No (API key if set) |
| `/collections/{name}/points/search` | POST | Vector search | No (API key if set) |

### 5.2 PostgreSQL (:5432)

**Note:** Direct database access is not exposed via HTTP. Use service APIs.

### 5.3 Redis (:6379)

**Note:** Redis protocol only, no HTTP interface.

---

## 6. Authentication Reference

### 6.1 Authentication Methods by Service

| Service | Auth Method | Header/Location |
|---------|-------------|-----------------|
| Main RAG (:8000) | None (public) | - |
| Chatbot Platform - Public | None (slug-based) | URL path |
| Chatbot Platform - Org Admin | API Key | `X-API-Key: <key>` |
| Chatbot Platform - Platform Admin | Platform Key | `X-Platform-Key: <key>` |
| Admin Chat (:8001) | API Key | `X-API-Key: <key>` or `Authorization: Bearer <token>` |
| Claims DCAL (:8300) | JWT | `Authorization: Bearer <jwt>` |

### 6.2 JWT Token Structure (RS256)

```json
{
  "header": {
    "alg": "RS256",
    "typ": "JWT"
  },
  "payload": {
    "sub": "user-id",
    "org": "organization-id",
    "role": "admin|user|reviewer",
    "iat": 1700000000,
    "exp": 1700003600
  }
}
```

### 6.3 API Key Format

- **Organization API Keys:** `hiva_{prefix}_{random}` (e.g., `hiva_osun_a1b2c3d4`)
- **Platform Admin Keys:** Configured in environment (e.g., `oshis-platform-admin-key-2025`)

---

## 7. Multi-Tenant State Examples

### 7.1 Migrated State Organizations

| State | Slug | State Code | Status | Chunks |
|-------|------|------------|--------|--------|
| Osun | `osun` | OS | Active | 87 |
| Zamfara | `zamfara` | ZM | Active | 282 |
| Abuja (FCT) | `abuja` | FCT | Active | 0 (placeholder) |
| Kano | `kano` | KN | Active | 0 (placeholder) |
| Kaduna | `kaduna` | KD | Active | 0 (placeholder) |
| Kogi | `kogi` | KG | Active | 0 (placeholder) |
| Rivers | `rivers` | RV | Active | 0 (placeholder) |
| Sokoto | `sokoto` | SK | Active | 0 (placeholder) |
| Adamawa | `adamawa` | AD | Active | 0 (placeholder) |

### 7.2 Example: Osun State Chatbot

**Public Chat:**
```bash
curl -X POST http://localhost:8400/api/v1/chat/osun \
  -H "Content-Type: application/json" \
  -d '{
    "message": "What providers are in Osogbo?",
    "external_user_id": "user-123",
    "channel": "web"
  }'
```

**Get Config:**
```bash
curl http://localhost:8400/api/v1/chat/osun/config
```

**WebSocket:**
```javascript
const ws = new WebSocket('ws://localhost:8400/api/v1/chat/osun/ws');
ws.send(JSON.stringify({
  message: "What providers are in Osogbo?",
  external_user_id: "user-123"
}));
```

### 7.3 Example: Zamfara State Chatbot

**Public Chat:**
```bash
curl -X POST http://localhost:8400/api/v1/chat/zamfara \
  -H "Content-Type: application/json" \
  -d '{
    "message": "How do I enroll?",
    "external_user_id": "user-456",
    "channel": "web"
  }'
```

### 7.4 Tenant Isolation Verification

To verify tenant isolation:

```sql
-- This query should return 0 (no cross-tenant data)
SELECT COUNT(*) 
FROM vectors 
WHERE tenant_id = 'osun' 
AND chatbot_id IN (
  SELECT id FROM chatbots WHERE tenant_id = 'zamfara'
);
```

---

## Appendix A: Response Status Codes

| Code | Meaning | Typical Usage |
|------|---------|---------------|
| 200 | OK | Successful GET/POST |
| 201 | Created | Resource created |
| 204 | No Content | Delete successful |
| 400 | Bad Request | Invalid input |
| 401 | Unauthorized | Missing/invalid auth |
| 403 | Forbidden | Valid auth, no permission |
| 404 | Not Found | Resource not found |
| 409 | Conflict | Duplicate/resource conflict |
| 422 | Unprocessable Entity | Validation error |
| 429 | Too Many Requests | Rate limit exceeded |
| 500 | Internal Server Error | Server error |

## Appendix B: Rate Limits

| Service | Limit | Window |
|---------|-------|--------|
| Main RAG (:8000) | 60 req/min | 1 minute |
| Chatbot Platform (:8400) | 60 req/min | 1 minute (configurable per org) |
| Admin Chat (:8001) | 30 req/min | 1 minute |
| Claims DCAL (:8300) | 100 req/min | 1 minute |

## Appendix C: Environment Variables

### Main RAG (:8000)
- `GROQ_API_KEY` - Groq API key
- `REDIS_URL` - Redis connection string
- `QDRANT_HOST` - Qdrant host

### Chatbot Platform (:8400)
- `DATABASE_URL` - PostgreSQL connection
- `REDIS_URL` - Redis connection
- `PLATFORM_ADMIN_KEY` - Platform admin authentication
- `GROQ_API_KEY` - Groq API key

---

**Document Version:** 1.0  
**Last Updated:** 2026-02-17  
**Maintainer:** HIVA Platform Team
