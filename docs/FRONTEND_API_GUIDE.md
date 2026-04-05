# HIVA Chatbot Platform — Frontend API Guide

**Base URL:** `http://localhost:8400` (dev) · `https://api.hiva.chat` (prod)
**Interactive docs:** `{BASE_URL}/docs`
**Last updated:** 2026-03-04

---

## Routing quick-reference

| Feature | Frontend prefix | Handled by |
|---------|----------------|------------|
| Auth (login, refresh) | `/api/v1/agency/auth/` | Port 8400 |
| Chatbot management (CRUD, docs, embed) | `/api/v1/agency/` | Port 8400 |
| **Org DB connections, insights, query chat** | **`/api/v1/db-chat/`** | Port 8001 (via nginx rewrite) |
| Public chat / widget | `/api/v1/chat`, `/api/v1/widget` | Port 8400 |

The **same JWT** issued by `POST /api/v1/agency/auth/login` is accepted by both
`/api/v1/agency/*` (Port 8400) and `/api/v1/db-chat/*` (Port 8001). There is no
second login and no token exchange step.

---

## Table of Contents

1. [Authentication](#1-authentication)
2. [Login Credentials — All 9 States](#2-login-credentials--all-9-states)
3. [Agency Dashboard Endpoints](#3-agency-dashboard-endpoints)
4. [Org DB Chat Endpoints](#4-org-db-chat-endpoints)
5. [Public Chat / Widget Endpoints](#5-public-chat--widget-endpoints)
6. [Error Reference](#6-error-reference)
7. [TypeScript Types](#7-typescript-types)
8. [Known Dev Quirks](#8-known-dev-quirks)

---

## 1. Authentication

### How it works

1. Call `POST /api/v1/agency/auth/login` with email, password, and state_code.
2. Store the `access_token` from the response.
3. Pass it as a Bearer token on every protected request:
   ```
   Authorization: Bearer <access_token>
   ```

### Login request

```
POST /api/v1/agency/auth/login
Content-Type: application/json
```

```json
{
  "email": "admin@osun.gov.ng",
  "password": "Password123!",
  "state_code": "osun"
}
```

**Field rules:**

| Field        | Type   | Rules                          |
|--------------|--------|-------------------------------|
| `email`      | string | min 5 chars, max 255 chars     |
| `password`   | string | min 8 chars                    |
| `state_code` | string | min 2 chars, max 10 chars; case-insensitive (backend uppercases it) |

**Extracting `state_code` from email:**

```ts
// admin@osun.gov.ng  →  "osun"
// admin@zamfara.gov.ng  →  "zamfara"
function getStateCode(email: string): string {
  const domain = email.split('@')[1] ?? '';      // "osun.gov.ng"
  return domain.split('.')[0] ?? '';             // "osun"
}
```

### Login response

```json
{
  "access_token": "aabe0acc-7f3a-...",
  "refresh_token": "refresh_ee64a201-...",
  "org_id": "aabe0acc-7f3a-4d12-9e1b-...",
  "org_name": "Osun State Health Insurance Agency (OHIS)",
  "state_code": "OSUN",
  "role": "state_admin",
  "expires_in": 3600
}
```

> **Dev note:** `access_token` is currently the organization's UUID (not a signed JWT).
> Store it as-is and pass it in the `Authorization` header. Do not try to decode it as a JWT.

### Making authenticated requests

```ts
const headers = {
  'Content-Type': 'application/json',
  'Authorization': `Bearer ${accessToken}`,
};

const res = await fetch(`${BASE_URL}/api/v1/agency/chatbots`, { headers });
```

---

## 2. Login Credentials — All 9 States

All states use the same password format for development. Any string ≥ 8 characters works.

| State    | Email                    | state_code (send) | state_code (stored) |
|----------|--------------------------|-------------------|---------------------|
| Osun     | `admin@osun.gov.ng`      | `osun`            | `OSUN`              |
| Zamfara  | `admin@zamfara.gov.ng`   | `zamfara`         | `ZAMFARA`           |
| Adamawa  | `admin@adamawa.gov.ng`   | `adamawa`         | `ADAMAWA`           |
| Kogi     | `admin@kogi.gov.ng`      | `kogi`            | `KOGI`              |
| Sokoto   | `admin@sokoto.gov.ng`    | `sokoto`          | `SOKOTO`            |
| Rivers   | `admin@rivers.gov.ng`    | `rivers`          | `RIVERS`            |
| FCT      | `admin@fct.gov.ng`       | `fct`             | `FCT`               |
| Kaduna   | `admin@kaduna.gov.ng`    | `kaduna`          | `KADUNA`            |
| Kano     | `admin@kano.gov.ng`      | `kano`            | `KANO`              |

**Example test password:** `Password123!`

---

## 3. Agency Dashboard Endpoints

All endpoints below require `Authorization: Bearer <access_token>`.

---

### 3.1 List Chatbots

```
GET /api/v1/agency/chatbots
```

**Query params:**

| Param       | Type    | Default | Notes                                         |
|-------------|---------|---------|-----------------------------------------------|
| `page`      | integer | `1`     | Min: 1                                        |
| `page_size` | integer | `20`    | Min: 1, max: 100                              |
| `status`    | string  | —       | Filter: `draft` `active` `paused` `archived`  |

**Response:**
```json
{
  "items": [ ...ChatbotResponse ],
  "total": 5,
  "page": 1,
  "page_size": 20,
  "pages": 1
}
```

---

### 3.2 Create Chatbot

```
POST /api/v1/agency/chatbots/create
Content-Type: application/json
```

**Request body:**
```json
{
  "name": "OHIS Health Assistant",
  "template": "blank",
  "persona": {
    "name": "OHIS Assistant",
    "tone": "professional"
  },
  "domain_keywords": ["health insurance", "OHIS", "enrollment"]
}
```

| Field            | Required | Default  | Notes                                      |
|------------------|----------|----------|--------------------------------------------|
| `name`           | ✅       | —        | 2–255 chars                                |
| `template`       | —        | `"blank"` | See templates: `GET /api/v1/agency/templates` |
| `persona`        | —        | —        | Object with `name`, `tone`                 |
| `rag_config`     | —        | —        | RAG tuning config                          |
| `domain_keywords`| —        | —        | Array of strings, max 50                   |

**Response (201):**
```json
{
  "id": "uuid",
  "name": "OHIS Health Assistant",
  "slug": "ohis-health-assistant",
  "status": "draft",
  "embed_url": "https://api.hiva.chat/api/v1/chat/ohis-health-assistant",
  "widget_code": "<script src=\"...\"></script>",
  "direct_link": "https://...",
  "created_at": "2026-02-24T12:00:00Z"
}
```

---

### 3.3 Get Chatbot

```
GET /api/v1/agency/chatbots/{chatbot_id}
```

Returns the full `ChatbotResponse` object (see [TypeScript Types](#6-typescript-types)).

---

### 3.4 Activate / Pause Chatbot

```
POST /api/v1/agency/chatbots/{chatbot_id}/activate
POST /api/v1/agency/chatbots/{chatbot_id}/pause
```

No request body required. Returns updated `ChatbotResponse`.

**Status lifecycle:**
```
draft → active → paused → active
               ↓
            archived
```

---

### 3.5 Get Embed Code

```
GET /api/v1/agency/chatbots/{chatbot_id}/embed-code
```

**Response:**
```json
{
  "chatbot_id": "uuid",
  "chatbot_name": "OHIS Health Assistant",
  "slug": "ohis-health-assistant",
  "iframe_url": "https://...",
  "script_tag": "<script src=\"...\" data-chatbot-id=\"...\"></script>",
  "direct_link": "https://...",
  "qr_code_svg": "<svg>...</svg>"
}
```

---

### 3.6 Upload Document

```
POST /api/v1/agency/chatbots/{chatbot_id}/documents/upload
Content-Type: multipart/form-data
```

**Form fields:**

| Field     | Type | Required | Notes                              |
|-----------|------|----------|------------------------------------|
| `file`    | File | ✅       | PDF, DOCX, TXT, MD                 |
| `title`   | Text | —        | Display name; defaults to filename |

```ts
const form = new FormData();
form.append('file', fileBlob, 'policy.pdf');
form.append('title', 'Enrollment Policy 2026');

await fetch(`${BASE_URL}/api/v1/agency/chatbots/${chatbotId}/documents/upload`, {
  method: 'POST',
  headers: { Authorization: `Bearer ${token}` },
  body: form,
});
```

---

### 3.7 Document Status

```
GET /api/v1/agency/documents/{document_id}/status
```

**Response:**
```json
{
  "document_id": "uuid",
  "filename": "policy.pdf",
  "status": "processing",
  "progress_percent": 45,
  "chunk_count": null,
  "error_message": null,
  "created_at": "...",
  "updated_at": "..."
}
```

**`status` values:** `pending` · `processing` · `ready` · `error`

Poll this endpoint until `status === "ready"` before the chatbot can answer questions from the document.

---

### 3.8 List Documents for Chatbot

```
GET /api/v1/agency/chatbots/{chatbot_id}/documents
```

Returns an array of `DocumentStatusResponse`.

---

### 3.9 Delete Document

```
DELETE /api/v1/agency/documents/{document_id}
```

Returns `204 No Content` on success.

---

### 3.10 Available Templates

```
GET /api/v1/agency/templates
```

No auth required. Returns list of chatbot templates you can pass as `template` when creating a chatbot.

---

## 4. Public Chat / Widget Endpoints

These endpoints are **unauthenticated** — they're used by the embedded widget or end users.

---

### 4.1 Get Chatbot Config (for widget init)

```
GET /api/v1/chat/{slug}/config
```

**Response:**
```json
{
  "name": "OHIS Health Assistant",
  "slug": "ohis-health-assistant",
  "welcome_message": "Hello! How can I help you today?",
  "brand_color": "#006400"
}
```

Use this to populate the widget UI before the first message is sent.

---

### 4.2 Start Conversation

```
POST /api/v1/chat/{slug}/conversations?external_user_id=user123&channel=web
```

Creates a new conversation session. Returns a `conversation_id` UUID to pass with subsequent chat messages.

**Query params:**

| Param              | Type   | Notes                                         |
|--------------------|--------|-----------------------------------------------|
| `external_user_id` | string | Optional. Your own user identifier.           |
| `channel`          | string | Default: `"web"`. Also: `"mobile"`, `"embed"` |

---

### 4.3 Send Chat Message

```
POST /api/v1/chat/{slug}
Content-Type: application/json
```

**Request:**
```json
{
  "message": "How do I enroll in the health insurance scheme?",
  "conversation_id": "uuid-from-start-conversation",
  "external_user_id": "user123",
  "channel": "web"
}
```

| Field              | Required | Rules         |
|--------------------|----------|---------------|
| `message`          | ✅       | 1–4000 chars  |
| `conversation_id`  | —        | UUID; pass to maintain conversation history |
| `external_user_id` | —        | Your user ID  |
| `channel`          | —        | Default: `"web"` |

**Response:**
```json
{
  "conversation_id": "uuid",
  "message_id": "uuid",
  "answer": "To enroll, you need to visit your nearest OHIS office...",
  "confidence_level": "high",
  "confidence_score": 0.92,
  "is_grounded": true,
  "citations": [
    {
      "source": "Enrollment Policy 2026",
      "excerpt": "Enrollment requires..."
    }
  ],
  "retrieval_time_ms": 120,
  "generation_time_ms": 800
}
```

**`confidence_level` values:** `"high"` · `"medium"` · `"low"`

Use `confidence_level` to decide whether to show a "I'm not sure" disclaimer in the UI.

---

### 4.4 Language Selection

#### List supported languages
```
GET /api/v1/languages/supported
```
Returns the 8 supported languages. No auth required. Use this to populate the language dropdown.

```json
{
  "languages": [
    { "code": "ha",  "name": "Hausa",           "native_name": "Harshen Hausa" },
    { "code": "yo",  "name": "Yoruba",           "native_name": "Èdè Yorùbá" },
    { "code": "ig",  "name": "Igbo",             "native_name": "Asụsụ Igbo" },
    { "code": "pcm", "name": "Nigerian Pidgin",  "native_name": "Naijá" },
    { "code": "fr",  "name": "French",           "native_name": "Français" },
    { "code": "ar",  "name": "Arabic",           "native_name": "العربية" },
    { "code": "ff",  "name": "Fulfulde",         "native_name": "Fulfulde" },
    { "code": "en",  "name": "English",          "native_name": "English" }
  ]
}
```

#### Set session language (locks translation for the conversation)
```
PUT /api/v1/languages/session/{session_id}
Content-Type: application/json
```

**`session_id` — use the `conversation_id` from Step 4.2.**

```json
{ "language_code": "ha" }
```

Once set, ALL responses in this conversation are returned in the selected language regardless of what language the user types in. Setting `"en"` disables translation (English passthrough).

**Recommended flow:**
```
1. POST /api/v1/chat/{slug}/conversations   → get conversation_id
2. PUT  /api/v1/languages/session/{conversation_id}   → set language
3. POST /api/v1/chat/{slug}  (with conversation_id in body)  → chat
```

If your widget selects language BEFORE step 1 (e.g. on a splash screen), store the selection locally and call the PUT immediately after receiving the `conversation_id` in step 1, before the first message is sent.

**Alternative — stable client session token:**
If your frontend maintains a stable session token in `localStorage`, you may also:
1. Call `PUT /api/v1/languages/session/{your_token}` when the user selects a language.
2. Send `X-Session-ID: {your_token}` header on every chat request.

The backend will honour the token and automatically migrate the stored language to the `conversation_id` for that request.

---

### 4.4 Widget Config (JSON)

```
GET /api/v1/widget/{slug}/config.json
```

Machine-readable config for the embeddable widget.

---

### 4.5 Widget Embed Script

```
GET /api/v1/widget/{slug}/embed.js
```

Serves the widget JavaScript bundle. This is the script returned in `script_tag` from the embed-code endpoint.

---

## 5. Error Reference

| HTTP | When it happens | What to show user |
|------|-----------------|-------------------|
| `400` | Bad request (malformed JSON) | "Something went wrong, please try again." |
| `401` | Invalid credentials / bad token | "Email or password is incorrect." |
| `403` | Token valid but no permission | "You don't have access to this resource." |
| `404` | Chatbot/document not found | "Resource not found." |
| `422` | Validation failure (missing/invalid fields) | Show field-level errors from `detail` array |
| `429` | Rate limited (too many failed logins) | "Too many attempts. Please wait before trying again." |
| `500` | Server error | "Server error. Please try again later." |

### 422 error shape

```json
{
  "detail": [
    {
      "type": "missing",
      "loc": ["body", "state_code"],
      "msg": "Field required",
      "input": {}
    }
  ]
}
```

Parse `detail[].loc` to map errors to specific form fields.

### 429 rate limiting

The server rate-limits repeated failed login attempts. If you receive 429, back off for at least **60 seconds** before retrying. Do not loop-retry automatically.

---

## 6. TypeScript Types

```ts
// ── Auth ──────────────────────────────────────────────────────────────────

interface LoginRequest {
  email: string;       // e.g. "admin@osun.gov.ng"
  password: string;    // min 8 chars
  state_code: string;  // e.g. "osun" (backend uppercases it)
}

interface LoginResponse {
  access_token: string;   // Pass as Bearer token
  refresh_token: string;
  org_id: string;         // UUID
  org_name: string;
  state_code: string;     // Uppercase, e.g. "OSUN"
  role: string;           // "state_admin"
  expires_in: number;     // seconds (3600)
}

// ── Chatbots ──────────────────────────────────────────────────────────────

type ChatbotStatus = 'draft' | 'active' | 'paused' | 'archived';

interface ChatbotResponse {
  id: string;
  organization_id: string;
  name: string;
  slug: string;
  status: ChatbotStatus;
  system_prompt: string | null;
  welcome_message: string;
  fallback_message: string | null;
  brand_color: string;        // hex, e.g. "#006400"
  temperature: number;        // 0.0–1.0
  top_k: number;
  min_confidence: number;
  enable_citations: boolean;
  enable_grounding: boolean;
  strict_domain: boolean;
  domain_keywords: Record<string, unknown> | null;
  created_at: string;         // ISO 8601
  updated_at: string;
}

interface AgencyChatbotCreate {
  name: string;               // 2–255 chars (required)
  template?: string;          // default: "blank"
  persona?: { name?: string; tone?: string };
  rag_config?: Record<string, unknown>;
  domain_keywords?: string[]; // max 50
}

interface AgencyChatbotResponse {
  id: string;
  name: string;
  slug: string;
  status: string;
  embed_url: string;
  widget_code: string;        // ready-to-paste <script> tag
  direct_link: string;
  created_at: string;
}

// ── Documents ─────────────────────────────────────────────────────────────

type DocumentStatus = 'pending' | 'processing' | 'ready' | 'error';

interface DocumentStatusResponse {
  document_id: string;
  filename: string;
  status: DocumentStatus;
  progress_percent: number;   // 0–100
  chunk_count: number | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

// ── Chat ──────────────────────────────────────────────────────────────────

interface ChatRequest {
  message: string;            // 1–4000 chars (required)
  conversation_id?: string;   // UUID; omit to start a new conversation
  external_user_id?: string;
  channel?: string;           // default: "web"
}

interface Citation {
  source: string;
  excerpt: string;
}

interface ChatResponse {
  conversation_id: string;
  message_id: string;
  answer: string;
  confidence_level: 'high' | 'medium' | 'low';
  confidence_score: number;   // 0.0–1.0
  is_grounded: boolean;
  citations: Citation[];
  retrieval_time_ms: number;
  generation_time_ms: number;
}

// ── Pagination ────────────────────────────────────────────────────────────

interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

// ── Embed ─────────────────────────────────────────────────────────────────

interface EmbedCodeResponse {
  chatbot_id: string;
  chatbot_name: string;
  slug: string;
  iframe_url: string;
  script_tag: string;
  direct_link: string;
  qr_code_svg: string | null;
}
```

---

## 7. Known Dev Quirks

### Token is a UUID, not a JWT

The `access_token` returned by login is the organization's database UUID, not a signed JWT. Do not try to base64-decode it or check for expiry client-side — just store it and send it as-is.

**What this means:**
- Token never actually expires (ignoring `expires_in: 3600`) in the current dev build
- No need to implement a token refresh flow yet
- This will change before production

### Any password ≥ 8 chars works

Password is validated for length only (Pydantic). The backend does not check the value against a stored hash in dev mode. Use any string ≥ 8 chars.

### Rate limiting on failed logins

After a few consecutive failed login attempts the server returns `429 Too Many Requests`. Wait ~60 seconds before retrying. Do not show a spinner and retry automatically — it will stay 429.

### `contact_email` must exactly match

The login query matches on both `state_code` AND `email` simultaneously. Sending the right state_code with the wrong email (or vice versa) returns `401`, not a helpful field error. Make sure the extraction logic always derives `state_code` from the same email being submitted.

### Document processing is async

After uploading a document, its `status` will be `pending` then `processing`. The chatbot cannot answer from it until status reaches `"ready"`. Poll `GET /api/v1/agency/documents/{document_id}/status` every 3–5 seconds.

---

## 4. Org DB Chat Endpoints

> **Base prefix:** `/api/v1/db-chat/`
> All endpoints require `Authorization: Bearer <access_token>` (the same JWT from login).
> Nginx rewrites `/api/v1/db-chat/<rest>` → Port 8001 `/api/v1/agency/<rest>`.

### DB Connections

```
GET    /api/v1/db-chat/connections          # list org connections
POST   /api/v1/db-chat/connections          # create connection
GET    /api/v1/db-chat/connections/{id}     # get connection detail
PUT    /api/v1/db-chat/connections/{id}     # update connection
DELETE /api/v1/db-chat/connections/{id}     # delete connection
POST   /api/v1/db-chat/connections/{id}/test    # test connectivity
GET    /api/v1/db-chat/connections/{id}/schema  # discover schema
```

### Insights

```
GET  /api/v1/db-chat/insights/{connection_id}?type=monthly_summary
GET  /api/v1/db-chat/insights/{connection_id}?type=top_diagnoses
GET  /api/v1/db-chat/insights/{connection_id}?type=claims_trend
GET  /api/v1/db-chat/insights/{connection_id}?type=facility_performance
GET  /api/v1/db-chat/insights/{connection_id}?type=anomaly_detection
```

### Natural-language query chat

```
POST /api/v1/db-chat/chat/query
Content-Type: application/json

{
  "message": "How many claims were submitted in January?",
  "connection_id": "<uuid>"
}
```

Response includes `visualization_type` hint (`table | bar_chart | line_chart | none`).

### Token usage note

The JWT issued at login contains `org_id` and `org_role`. Port 8001 uses these
claims to scope all DB Chat queries to the caller's org only. Never pass a
connection that belongs to a different org — the server will reject it with 403.

---

### Chatbot must be `active` to accept chat messages

A newly created chatbot has status `draft`. You must call `POST /api/v1/agency/chatbots/{id}/activate` before end users can chat with it.
