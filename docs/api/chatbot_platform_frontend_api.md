# HIVA Chatbot Platform — Frontend API Reference

**Base URL:** `http://<your-host>:8400` (or via nginx at `/api/`)
**Content-Type:** `application/json` for all POST/PATCH requests
**Auth:** Public chat endpoints require no key. Management endpoints require `X-API-Key: <org-key>` header.

---

## 1. Public Chat Endpoints (no auth)

### `POST /api/v1/chat/{slug}`

Send a user message and get a full response with citations and agent state.

**Path param:** `slug` — chatbot identifier (e.g. `hiva-medichat`)

**Request body:**
```json
{
  "message": "My patient is 36 weeks pregnant with a headache",
  "conversation_id": "84486a5a-cd7e-4522-9ab1-3d1a5eda9c9a",  // optional — omit to start new
  "external_user_id": "user-123",                               // optional — your user ID
  "channel": "web"                                              // optional — web | mobile | whatsapp
}
```

**Request headers:**
```
X-Session-ID: <your-uuid>   // optional — send to resume agentic session; echoed back in response header
```

**Response headers:**
```
X-Session-ID: <uuid>        // always returned — persist and send back on every turn for same session
```

**Response body (200):**
```json
{
  "conversation_id": "84486a5a-cd7e-4522-9ab1-3d1a5eda9c9a",
  "message_id":      "d0320880-a724-4da6-95b7-7efa9fbd718e",
  "answer":          "...",
  "confidence_level": "HIGH",    // HIGH | MEDIUM | LOW
  "confidence_score": 0.87,      // 0.0 – 1.0
  "is_grounded":      true,
  "retrieval_time_ms": 312,
  "generation_time_ms": 840,
  "citations": [
    {
      "document_id":      "uuid",
      "filename":         "PPH_Protocol_2024.pdf",
      "chunk_index":      4,
      "content_preview":  "First 150 chars of the matched chunk…",
      "score":            0.91
    }
  ],
  "agent": {
    "mode":              "agentic",   // "agentic" | "passive"
    "phase":             "INTAKE",    // INTAKE | ASSESS | CLARIFY | DANGER_CHECK | DIAGNOSE | TREAT | "passive"
    "confidence":        80,          // integer 0–100; null in passive mode
    "is_clinical":       true,
    "danger_signs":      ["BP ≥ 160/110 detected", "severe intractable headache"],
    "working_diagnosis": null,        // populated in DIAGNOSE/TREAT phases
    "protocol_cited":    "WHO PPH Protocol §3.4",
    "document_section":  "Chapter 3: Haemorrhage Management",
    "handover_note":     null,        // populated when referral is recommended
    "session_id":        "your-uuid",
    "turn_count":        1,
    "degraded":          false,       // true if LLM JSON parsing failed 3× and fell back to passive
    "degraded_reason":   null         // "llm_json_failures" | null
  }
}
```

**Session continuity pattern (critical):**
```js
// Store X-Session-ID from every response and send it back on the next turn
const response = await fetch(`/api/v1/chat/${slug}`, {
  method: 'POST',
  headers: {
    'Content-Type': 'application/json',
    ...(sessionId && { 'X-Session-ID': sessionId }),
  },
  body: JSON.stringify({ message, conversation_id: convId }),
});
sessionId = response.headers.get('X-Session-ID'); // always update
const data = await response.json();
convId = data.conversation_id;
```

---

### `GET /api/v1/chat/{slug}/config`

Fetch brand config before rendering the widget. No auth.

**Response (200):**
```json
{
  "name":            "HIVA MediChat",
  "slug":            "hiva-medichat",
  "welcome_message": "Hello! I'm HIVA, your maternal health assistant.",
  "brand_color":     "#2563eb"
}
```

---

### `POST /api/v1/chat/{slug}/conversations`

Explicitly create a conversation before the first message (optional — the chat endpoint creates one automatically).

**Query params (optional):** `external_user_id=user-123&channel=mobile`

**Response (200):**
```json
{
  "conversation_id": "uuid",
  "chatbot_name":    "HIVA MediChat",
  "welcome_message": "Hello! I'm HIVA…"
}
```

---

### `GET /api/v1/chat/{slug}`

Returns a standalone HTML chat UI page. Useful for iframe embeds or quick demos. No integration work needed.

---

### WebSocket `ws://<host>:8400/api/v1/chat/{slug}/ws`

Streaming chat. Send JSON text frames; receive `typing` then `response` events.

**Client → Server frame:**
```json
{
  "message":         "My patient has a fever",
  "conversation_id": "uuid"   // optional
}
```

**Server → Client frames (in order):**
```json
{ "type": "typing", "conversation_id": "uuid" }

{
  "type":             "response",
  "conversation_id":  "uuid",
  "answer":           "…",
  "confidence_level": "HIGH",
  "confidence_score": 0.87,
  "is_grounded":      true,
  "citations":        []
}
```

> Note: WebSocket responses do not include the `agent` block. Use REST for agentic clinical sessions.

> Session continuity across transports: If a user starts a clinical session over REST and the frontend subsequently switches to WebSocket (e.g. for streaming), the agent session state is preserved in Redis under the same `X-Session-ID`. To resume the clinical FSM, switch back to REST with the same `X-Session-ID` header — the session will continue from its last phase. There is no mechanism to advance FSM phase over WebSocket.

---

## 2. Agent Session Endpoints

> **Feature flag:** These endpoints return `404` until the backend is restarted with `TRIAGE_AGENT_ENABLED=true`. All are no-auth (session ID is the only identifier).

### `GET /api/v1/agent/health`

Check agent subsystem status.

**Response (200):**
```json
{
  "redis_connected":     true,
  "active_sessions":     3,
  "engine_version":      "1.0.0",
  "clinical_classifier": "operational",
  "feature_enabled":     true
}
```

---

### `GET /api/v1/agent/session/{session_id}`

Inspect live session state (for debugging or resuming a session after reconnect).

**Query param (optional):** `chatbot_id=<uuid>` — narrows the lookup if the session ID could be ambiguous across chatbots.

**Response — active session (200):**
```json
{
  "active": true,
  "session": {
    "session_id":             "your-uuid",
    "chatbot_id":             "c585cd00-…",
    "phase":                  "ASSESS",
    "turn_count":             3,
    "mode":                   "agentic",
    "referral_recommended":   false,
    "danger_signs_seen":      ["BP ≥ 160/110 detected"],
    "chief_complaint":        "headache and swollen legs",
    "working_diagnosis":      null,
    "patient_age":            32,
    "gestational_age_weeks":  36,
    "last_active_at":         "2026-03-28T14:22:00Z",
    "failure_count":          0
  }
}
```

**Response — no session found (200):**
```json
{ "active": false }
```

---

### `DELETE /api/v1/agent/session/{session_id}`

Destroy a session (e.g. user ends the chat or logs out).

**Query param (optional):** `chatbot_id=<uuid>`

**Response (200):**
```json
{ "cleared": true }
```

---

### `POST /api/v1/agent/session/{session_id}/reset`

Reset a session back to `INTAKE` phase without destroying the session ID. Use this for "Start over" buttons.

**Query param (optional):** `chatbot_id=<uuid>`

**Response (200):**
```json
{
  "session_id": "your-uuid",
  "phase":      "INTAKE",
  "turn_count": 0,
  "mode":       "undetermined"
}
```

---

## 3. Chatbot Management Endpoints (Org Admin)

All require `X-API-Key: <org-api-key>` header.

### `POST /api/v1/chatbots`

Create a new chatbot.

**Request body:**
```json
{
  "name":            "HIVA MediChat",
  "system_prompt":   "You are a maternal health assistant…",
  "welcome_message": "Hello! I'm HIVA, your maternal health assistant.",
  "fallback_message":"I don't have information on that. Please contact support.",
  "brand_color":     "#2563eb",
  "temperature":     0.1,
  "top_k":           7,
  "min_confidence":  0.5,
  "enable_citations":true,
  "enable_grounding":true,
  "strict_domain":   true,
  "domain_keywords": ["maternal", "PPH", "antenatal"],
  "agent_mode":      "auto"    // "auto" | "force_agentic" | "force_passive"
}
```

**Response (201):** `ChatbotResponse` (see below)

---

### `GET /api/v1/chatbots`

List all chatbots for the authenticated org.

**Query params:** `page=1&page_size=20&status=active`
**Status values:** `draft` | `active` | `paused` | `archived`

**Response (200):**
```json
{
  "items": [ /* ChatbotResponse[] */ ],
  "total": 5,
  "page":  1,
  "page_size": 20,
  "pages": 1
}
```

---

### `GET /api/v1/chatbots/{chatbot_id}`

Get a single chatbot.

**Response (200) — ChatbotResponse:**
```json
{
  "id":               "c585cd00-0a60-4275-b686-261db9c1542e",
  "organization_id":  "043b100f-…",
  "name":             "HIVA MediChat",
  "slug":             "hiva-medichat",
  "status":           "active",
  "system_prompt":    "…",
  "welcome_message":  "Hello! I'm HIVA…",
  "fallback_message": "I don't have information on that.",
  "brand_color":      "#2563eb",
  "temperature":      0.1,
  "top_k":            7,
  "min_confidence":   0.5,
  "enable_citations": true,
  "enable_grounding": true,
  "strict_domain":    true,
  "domain_keywords":  null,
  "agent_mode":       "auto",
  "document_count":   12,
  "created_at":       "2026-02-27T08:59:54Z",
  "updated_at":       "2026-03-28T12:00:00Z"
}
```

---

### `PATCH /api/v1/chatbots/{chatbot_id}`

Update any chatbot field. All fields optional.

```json
{ "agent_mode": "force_passive" }
```

`agent_mode` controls agentic behaviour per-chatbot:
| Value | Behaviour |
|---|---|
| `"auto"` | Clinical intent detector decides; agentic if clinical, passive otherwise |
| `"force_agentic"` | Always agentic regardless of query content |
| `"force_passive"` | Always passive (standard RAG); disables agent entirely |

**When to use each `agent_mode` value:**

- **`auto`** — the default for all chatbots. Use this for any chatbot that may receive clinical queries. The intent detector adds under 5ms of latency and activates the FSM only when needed.
- **`force_agentic`** — use for chatbots deployed exclusively in clinical workflows where every conversation should be treated as a patient encounter regardless of phrasing. Skips intent detection entirely.
- **`force_passive`** — use for chatbots deployed in administrative, enrollment, or non-clinical support contexts (claims processing, document queries, HR FAQs). Disables intent detection and the FSM entirely, reducing per-request latency and eliminating Redis dependency for that chatbot. Set this at creation time for any chatbot that will never handle patient queries.

---

### `DELETE /api/v1/chatbots/{chatbot_id}`

Archives the chatbot (soft delete, status → `archived`). `204 No Content`.

---

### `POST /api/v1/chatbots/{chatbot_id}/activate`
### `POST /api/v1/chatbots/{chatbot_id}/pause`
### `POST /api/v1/chatbots/{chatbot_id}/archive`

Lifecycle transitions. Valid paths: `draft→active`, `active→paused`, `active/paused→archived`. Returns updated `ChatbotResponse` or `409 Conflict` if transition is invalid.

---

## 4. Agent Block Field Reference

Every `POST /api/v1/chat/{slug}` response contains an `agent` object. Here is the complete field guide:

| Field | Type | Always present | Description |
|---|---|---|---|
| `mode` | `"agentic"` \| `"passive"` | Yes | Whether this turn used the clinical FSM |
| `phase` | string \| `null` | Yes | FSM phase: `INTAKE` → `ASSESS` → `CLARIFY`? → `DANGER_CHECK` → `DIAGNOSE` → `TREAT`. `"passive"` when not agentic |
| `confidence` | int 0–100 \| `null` | Yes | LLM confidence for this turn. `null` in passive |
| `is_clinical` | bool | Yes | Whether the classifier flagged this query as clinical |
| `danger_signs` | string[] | Yes | List of active danger signs detected (empty when none) |
| `working_diagnosis` | string \| `null` | Yes | Populated in `DIAGNOSE` / `TREAT` phases |
| `protocol_cited` | string \| `null` | Yes | Protocol reference cited by LLM |
| `document_section` | string \| `null` | Yes | Specific KB section referenced |
| `handover_note` | string \| `null` | Yes | Populated when referral is recommended |
| `session_id` | string | Yes | The session UUID (same as `X-Session-ID` header) |
| `turn_count` | int | Yes | Number of turns in this session |
| `degraded` | bool | Yes | `true` if LLM JSON failed 3× and session fell back to passive |
| `degraded_reason` | `"llm_json_failures"` \| `null` | Yes | Reason for degradation |

**Recommended frontend behaviour:**
- Show a danger banner when `agent.danger_signs.length > 0`
- Show a referral notice when `agent.handover_note !== null`
- Show a "degraded mode" notice when `agent.degraded === true`
- Display `agent.phase` as a progress indicator during agentic sessions
- Persist `X-Session-ID` in `sessionStorage` per chatbot slug

---

## 5. Error Responses

All errors follow the same shape:
```json
{ "detail": "Chatbot 'bad-slug' not found or not active" }
```

| Status | Meaning |
|---|---|
| `400` | Validation error (field constraints, invalid `agent_mode`, etc.) |
| `401` | Missing `X-API-Key` |
| `403` | Key valid but org mismatch |
| `404` | Chatbot slug not found / feature flag off (`/agent/*`) |
| `409` | Invalid chatbot status transition |
| `422` | Request body schema error (Pydantic) |
| `429` | Chatbot quota reached for org |
| `500` | Internal error (check service logs) |
| `503` | Agent subsystem unavailable — Redis unreachable. Clinical reasoning is temporarily disabled; the response falls back to standard RAG mode. The `agent.degraded` field will be `true`. |

On `503`, do not surface a generic error. The response still contains an answer from the standard RAG pipeline. Show a notice: "Clinical reasoning is temporarily unavailable. Responses are in standard mode." and set `agent.degraded=true` in your local state.

---

## 6. Enabling Agentic Mode in Production

The `/api/v1/agent/*` endpoints are gated behind `TRIAGE_AGENT_ENABLED`. The chat endpoint itself always returns the `agent` block — the flag only gates the session inspection API.

To fully enable:
```bash
# Restart with flag on
export TRIAGE_AGENT_ENABLED=true
export SERVICE_NAME=hiva-chatbot PORT=8400
/opt/hiva/services/ai/chatbot_platform/venv/bin/python -m uvicorn main:app \
  --host 0.0.0.0 --port 8400 --workers 2

# Verify
curl http://localhost:8400/api/v1/agent/health
```
