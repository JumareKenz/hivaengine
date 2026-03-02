# OSUN & ZAMFARA - Complete API Reference

**Document Date:** 2026-02-17  
**Platform:** HIVA Chatbot Platform (:8400)  
**Status:** Production Ready

---

## 🏛️ OSUN STATE

### Organization Details

| Field | Value |
|-------|-------|
| **Name** | Osun State Health Insurance Scheme |
| **Organization ID** | `aabe0acc-7f3e-484a-a250-a1e4caa1ade3` |
| **Slug** | `osun-state-health-insurance-scheme` |
| **Contact Email** | info@osunhealth.gov.ng |

### Chatbot Details

| Field | Value |
|-------|-------|
| **Name** | OHIS Virtual Assistant |
| **Chatbot ID** | `8041f62e-715b-4af6-be2b-95b79bc24a94` |
| **Slug** | `ohis-assistant` |
| **Status** | Active |
| **Documents** | 4 |
| **Total Chunks** | 87 |

### Uploaded Documents

| Filename | Chunks | Content Type |
|----------|--------|--------------|
| `OSHIS_Drug_Pricing.md` | 49 | Drug pricing catalog |
| `OSHIS_Benefit_Package.md` | 17 | Benefit package details |
| `OSHIS_Services_Pricing.md` | 12 | Services & pricing |
| `OSHIS_FAQs.md` | 9 | Frequently asked questions |

### API Keys

| Key Prefix | Label | Created |
|------------|-------|---------|
| `oshis` | Production Key | 2026-02-16 |

**Note:** Full API key was shown once at creation. Only prefix is stored.

---

## 🏛️ ZAMFARA STATE

### Organization Details

| Field | Value |
|-------|-------|
| **Name** | Zamfara State Health Insurance (ZAMCHEMA) |
| **Organization ID** | `ecb78e13-28ba-44c1-aabe-a544304bda69` |
| **Slug** | `zamfara-state-health-insurance-zamchema` |
| **Contact Email** | admin@zamchema.gov.ng |

### Chatbot Details

| Field | Value |
|-------|-------|
| **Name** | ZAM Health Assistant |
| **Chatbot ID** | `fd7221e8-a1a1-4d73-8988-f5e0e05f4c90` |
| **Slug** | `zam-health-assistant` |
| **Status** | Active |
| **Documents** | 2 |
| **Total Chunks** | 282 |

### Uploaded Documents

| Filename | Chunks | Content Type |
|----------|--------|--------------|
| `ZAMCHEMA OPG.docx` | 171 | Operational Guidelines |
| `ZAMCHEMA GAZETTE.docx` | 111 | Official Gazette |

### API Keys

| Key Prefix | Label | Created |
|------------|-------|---------|
| `cp_JJWB_ac` | zamfara-migration-key | 2026-02-17 |
| `cp_S2gw9pk` | zamfara-migration-key | 2026-02-17 |
| `cp_W-WFQPT` | zamfara-migration-key | 2026-02-17 |

**Note:** Full API keys were shown once at creation. Only prefixes are stored.

---

## 🔌 ALL API ENDPOINTS

### Base URL
```
http://localhost:8400
```

---

## OSUN ENDPOINTS

### Public Endpoints (No Authentication)

#### 1. Get Chatbot Config
```http
GET /api/v1/chat/ohis-assistant/config
```

**Response:**
```json
{
  "name": "OHIS Virtual Assistant",
  "slug": "ohis-assistant",
  "welcome_message": "E ku aaro / Welcome! I am your OHIS virtual assistant...",
  "brand_color": "#2E7D32"
}
```

---

#### 2. Send Chat Message
```http
POST /api/v1/chat/ohis-assistant
Content-Type: application/json
```

**Request Body:**
```json
{
  "message": "What drugs are covered for malaria?",
  "conversation_id": "optional-uuid",
  "external_user_id": "user-123",
  "channel": "web"
}
```

**Response:**
```json
{
  "conversation_id": "uuid",
  "message_id": "uuid",
  "answer": "Based on OSHIS drug pricing...",
  "confidence_level": "HIGH",
  "confidence_score": 0.85,
  "is_grounded": true,
  "citations": [
    {
      "document_id": "uuid",
      "chunk_index": 0,
      "score": 0.85,
      "content_preview": "..."
    }
  ],
  "retrieval_time_ms": 26,
  "generation_time_ms": 74
}
```

---

#### 3. Start Conversation
```http
POST /api/v1/chat/ohis-assistant/conversations
Content-Type: application/json
```

**Request Body:**
```json
{
  "external_user_id": "user-123",
  "channel": "web"
}
```

**Response:**
```json
{
  "conversation_id": "uuid",
  "chatbot_name": "OHIS Virtual Assistant",
  "welcome_message": "E ku aaro / Welcome!..."
}
```

---

#### 4. WebSocket Chat (Streaming)
```http
WS /api/v1/chat/ohis-assistant/ws
```

**Message Format:**
```json
{
  "message": "Hello",
  "conversation_id": "optional-uuid",
  "external_user_id": "user-123"
}
```

---

#### 5. Widget Embed JavaScript
```http
GET /api/v1/widget/ohis-assistant/embed.js
```

**Response:** `application/javascript`

---

#### 6. Widget Config JSON
```http
GET /api/v1/widget/ohis-assistant/config.json
```

**Response:**
```json
{
  "slug": "ohis-assistant",
  "name": "OHIS Virtual Assistant",
  "brand_color": "#2E7D32",
  "welcome_message": "E ku aaro / Welcome!..."
}
```

---

### Organization Admin Endpoints (Requires X-API-Key)

#### 7. List Organization Chatbots
```http
GET /api/v1/chatbots
X-API-Key: {oshis-full-api-key}
```

---

#### 8. Get Chatbot Details
```http
GET /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94
X-API-Key: {oshis-full-api-key}
```

---

#### 9. Update Chatbot
```http
PATCH /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94
X-API-Key: {oshis-full-api-key}
Content-Type: application/json
```

**Request Body:**
```json
{
  "welcome_message": "New welcome message",
  "brand_color": "#FF0000"
}
```

---

#### 10. Upload Document
```http
POST /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/documents
X-API-Key: {oshis-full-api-key}
Content-Type: multipart/form-data
```

**Form Data:**
- `file`: PDF, DOCX, TXT, or MD file

---

#### 11. List Documents
```http
GET /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/documents
X-API-Key: {oshis-full-api-key}
```

---

#### 12. Delete Document
```http
DELETE /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/documents/{doc_id}
X-API-Key: {oshis-full-api-key}
```

---

#### 13. List Conversations
```http
GET /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/conversations
X-API-Key: {oshis-full-api-key}
```

**Query Parameters:**
- `page`: Page number (default: 1)
- `page_size`: Items per page (default: 20, max: 100)

---

#### 14. Get Conversation Details
```http
GET /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/conversations/{conv_id}
X-API-Key: {oshis-full-api-key}
```

---

#### 15. Rate Conversation
```http
POST /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/conversations/{conv_id}/rate
X-API-Key: {oshis-full-api-key}
Content-Type: application/json
```

**Request Body:**
```json
{
  "rating": 5
}
```

---

#### 16. Get Analytics Summary
```http
GET /api/v1/analytics/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/summary
X-API-Key: {oshis-full-api-key}
```

**Query Parameters:**
- `days`: Number of days to analyze (1-365, default: 30)

---

#### 17. Get Topic Clusters
```http
GET /api/v1/analytics/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/topics
X-API-Key: {oshis-full-api-key}
```

---

#### 18. Get Knowledge Gaps
```http
GET /api/v1/analytics/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/gaps
X-API-Key: {oshis-full-api-key}
```

---

## ZAMFARA ENDPOINTS

### Public Endpoints (No Authentication)

#### 1. Get Chatbot Config
```http
GET /api/v1/chat/zam-health-assistant/config
```

**Response:**
```json
{
  "name": "ZAM Health Assistant",
  "slug": "zam-health-assistant",
  "welcome_message": "Hello! I'm HIVA, and I'm here to help you with Zamfara State Health Insurance...",
  "brand_color": "#2563eb"
}
```

---

#### 2. Send Chat Message
```http
POST /api/v1/chat/zam-health-assistant
Content-Type: application/json
```

**Request Body:**
```json
{
  "message": "How do I enroll in ZAMCHEMA?",
  "conversation_id": "optional-uuid",
  "external_user_id": "user-456",
  "channel": "web"
}
```

**Response:**
```json
{
  "conversation_id": "uuid",
  "message_id": "uuid",
  "answer": "Zamfara State Contributory Healthcare Management Agency (ZAMCHEMA) was established by Law No.4 of 2019...",
  "confidence_level": "MEDIUM",
  "confidence_score": 0.73,
  "is_grounded": true,
  "citations": [
    {
      "document_id": "uuid",
      "chunk_index": 4,
      "score": 0.73,
      "content_preview": "..."
    }
  ],
  "retrieval_time_ms": 28,
  "generation_time_ms": 79
}
```

---

#### 3. Start Conversation
```http
POST /api/v1/chat/zam-health-assistant/conversations
Content-Type: application/json
```

**Request Body:**
```json
{
  "external_user_id": "user-456",
  "channel": "web"
}
```

---

#### 4. WebSocket Chat (Streaming)
```http
WS /api/v1/chat/zam-health-assistant/ws
```

---

#### 5. Widget Embed JavaScript
```http
GET /api/v1/widget/zam-health-assistant/embed.js
```

---

#### 6. Widget Config JSON
```http
GET /api/v1/widget/zam-health-assistant/config.json
```

**Response:**
```json
{
  "slug": "zam-health-assistant",
  "name": "ZAM Health Assistant",
  "brand_color": "#2563eb",
  "welcome_message": "Hello! I'm HIVA..."
}
```

---

### Organization Admin Endpoints (Requires X-API-Key)

#### 7. List Organization Chatbots
```http
GET /api/v1/chatbots
X-API-Key: {zamchema-full-api-key}
```

---

#### 8. Get Chatbot Details
```http
GET /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90
X-API-Key: {zamchema-full-api-key}
```

---

#### 9. Update Chatbot
```http
PATCH /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90
X-API-Key: {zamchema-full-api-key}
Content-Type: application/json
```

---

#### 10. Upload Document
```http
POST /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/documents
X-API-Key: {zamchema-full-api-key}
Content-Type: multipart/form-data
```

---

#### 11. List Documents
```http
GET /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/documents
X-API-Key: {zamchema-full-api-key}
```

---

#### 12. Delete Document
```http
DELETE /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/documents/{doc_id}
X-API-Key: {zamchema-full-api-key}
```

---

#### 13. List Conversations
```http
GET /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/conversations
X-API-Key: {zamchema-full-api-key}
```

---

#### 14. Get Conversation Details
```http
GET /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/conversations/{conv_id}
X-API-Key: {zamchema-full-api-key}
```

---

#### 15. Rate Conversation
```http
POST /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/conversations/{conv_id}/rate
X-API-Key: {zamchema-full-api-key}
Content-Type: application/json
```

---

#### 16. Get Analytics Summary
```http
GET /api/v1/analytics/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/summary
X-API-Key: {zamchema-full-api-key}
```

---

#### 17. Get Topic Clusters
```http
GET /api/v1/analytics/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/topics
X-API-Key: {zamchema-full-api-key}
```

---

#### 18. Get Knowledge Gaps
```http
GET /api/v1/analytics/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/gaps
X-API-Key: {zamchema-full-api-key}
```

---

## Platform Admin Endpoints (Requires X-Platform-Key)

### Generate New API Key for Osun
```http
POST /api/v1/organizations/aabe0acc-7f3e-484a-a250-a1e4caa1ade3/api-keys
X-Platform-Key: oshis-platform-admin-key-2025
Content-Type: application/json

{
  "label": "New API Key",
  "expires_in_days": 365
}
```

---

### Generate New API Key for Zamfara
```http
POST /api/v1/organizations/ecb78e13-28ba-44c1-aabe-a544304bda69/api-keys
X-Platform-Key: oshis-platform-admin-key-2025
Content-Type: application/json

{
  "label": "New API Key",
  "expires_in_days": 365
}
```

---

## 💻 Usage Examples

### Query Osun Chatbot
```bash
curl -X POST http://localhost:8400/api/v1/chat/ohis-assistant \
  -H "Content-Type: application/json" \
  -d '{
    "message": "What is the price of Artemisinin?",
    "external_user_id": "user-123"
  }'
```

### Query Zamfara Chatbot
```bash
curl -X POST http://localhost:8400/api/v1/chat/zam-health-assistant \
  -H "Content-Type: application/json" \
  -d '{
    "message": "What is the formal sector enrollment process?",
    "external_user_id": "user-456"
  }'
```

### Upload Document to Osun
```bash
curl -X POST http://localhost:8400/api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/documents \
  -H "X-API-Key: {your-osun-api-key}" \
  -F "file=@/path/to/new_policy.pdf"
```

### Upload Document to Zamfara
```bash
curl -X POST http://localhost:8400/api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/documents \
  -H "X-API-Key: {your-zamfara-api-key}" \
  -F "file=@/path/to/new_gazette.pdf"
```

---

## 📊 Quick Reference Table

| Endpoint Type | Osun | Zamfara | Auth |
|--------------|------|---------|------|
| **Public Chat** | `POST /api/v1/chat/ohis-assistant` | `POST /api/v1/chat/zam-health-assistant` | None |
| **Get Config** | `GET /api/v1/chat/ohis-assistant/config` | `GET /api/v1/chat/zam-health-assistant/config` | None |
| **Widget JS** | `GET /api/v1/widget/ohis-assistant/embed.js` | `GET /api/v1/widget/zam-health-assistant/embed.js` | None |
| **List Chatbots** | `GET /api/v1/chatbots` | `GET /api/v1/chatbots` | X-API-Key |
| **Upload Doc** | `POST /api/v1/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/documents` | `POST /api/v1/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/documents` | X-API-Key |
| **Analytics** | `GET /api/v1/analytics/chatbots/8041f62e-715b-4af6-be2b-95b79bc24a94/summary` | `GET /api/v1/analytics/chatbots/fd7221e8-a1a1-4d73-8988-f5e0e05f4c90/summary` | X-API-Key |

---

**Document Version:** 1.0  
**Last Updated:** 2026-02-17  
**Platform:** HIVA Chatbot Platform v1.0.0
