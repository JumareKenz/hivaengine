# DHIS2 Data Tab Chat — Findings & Fixes

---

# Issue 1: Session Persistence Failure — Phase 1 Findings

**Date:** 2026-06-17  
**Auditor:** HIVA Developer  
**Scope:** Portal DHIS2 "Data" tab chat — natural language query widget

---

## Root Cause(s) — Ranked by Confidence

### 1. (HIGH CONFIDENCE) Query endpoint does NOT auto-persist messages to the DB

**Evidence:**  
- `services/ai/admin_chat/app/api/v1/portal/chat.py:312` — the `POST /chat/query` endpoint saves session state ONLY to in-memory `_SessionStore` (a Python dict with 1-hour TTL and 500-entry cap). It does **not** call the persistence layer (`chat_sessions` table) at any point.
- `services/ai/admin_chat/app/api/v1/portal/chat_sessions.py` — the `PATCH /chat/sessions/{id}` endpoint (the only write path to the DB) is a standalone endpoint. **Nothing in the query pipeline calls it.**
- `grep` across the entire `app/` directory for any import of `chat_sessions` or calls to the PATCH endpoint from internal code: **zero results**.

**Conclusion:** The two systems are architecturally disconnected. The `chat_sessions` table and its CRUD API exist, but the query execution flow never writes to them. Message persistence depends entirely on the **frontend** calling `PATCH /chat/sessions/{id}` after every turn. If the frontend does not do this (which is evidently the case), messages are never persisted.

### 2. (HIGH CONFIDENCE) In-memory session store is ephemeral — server restart = total data loss

**Evidence:**  
- `chat.py:65-88` — `_SessionStore` is a plain `OrderedDict` in process memory.
- TTL is 3600 seconds (1 hour). Any session idle for >1 hour is evicted.
- Max 500 entries — under load, older sessions are evicted FIFO.
- No Redis fallback, no disk persistence, no WAL.
- On uvicorn restart (deploy, crash, OOM): **all in-memory sessions are lost**.

### 3. (MEDIUM CONFIDENCE) Session ID lifecycle gap — no auto-creation on first query

**Evidence:**  
- `chat.py:232` — if the frontend doesn't provide a `session_id` in the query payload, a new UUID is generated. This ID is returned in the response and stored in the ephemeral `_SessionStore`.
- However, `chat_sessions.py:136-177` — a corresponding row in `chat_sessions` is only created via an explicit `POST /chat/sessions` call.
- If the frontend sends queries without first calling `POST /chat/sessions`, the session ID exists only in memory and has no DB backing. Even if the frontend later calls `PATCH /chat/sessions/{id}`, it will get a **404** because no row exists.

### 4. (MEDIUM CONFIDENCE) No auto-title or message capture on the query path

**Evidence:**  
- The query endpoint (`chat.py`) returns `session_id` in its response but does NOT:
  - Create a DB session row
  - Append the user question as a message
  - Append the assistant answer as a message
  - Update `updated_at`
- Title auto-generation only fires inside `PATCH /chat/sessions/{id}` at line 395-409, which is never called from the query flow.

---

## Causal Chain

```
User sends question via Data tab chat UI
    ↓
Frontend calls POST /api/v1/portal/chat/query
    ↓
Backend executes DHIS2 analytics query, generates answer
    ↓
Backend stores metadata in ephemeral in-memory _SessionStore (TTL 1h)
    ↓
Backend returns {success, answer, data, session_id} to frontend
    ↓
*** HERE IS THE GAP ***
    ↓
Frontend SHOULD call PATCH /chat/sessions/{id} with user msg + assistant msg
    ↓
Frontend DOES NOT do this (or does so inconsistently)
    ↓
Messages exist only in frontend component state (React/memory)
    ↓
On refresh / navigation / tab close: messages are gone
    ↓
On return: GET /chat/sessions lists empty or stale sessions
    ↓
User cannot resume prior analysis thread
```

---

## Hypotheses — Confirmation/Elimination

| # | Hypothesis | Status | Evidence |
|---|-----------|--------|----------|
| 1 | State lives only in frontend memory/React state with no backend write | **CONFIRMED** | No server-side code bridges query→persistence. Backend relies on frontend to call PATCH. |
| 2 | Backend write succeeds but restore query is malformed | **RULED OUT** | `GET /chat/sessions/{id}` correctly reads from same table that PATCH writes to. |
| 3 | Race condition: unmount before async save | **PLAUSIBLE but secondary** | Even if frontend attempts save, the primary issue is that no save is initiated server-side. |
| 4 | Save keyed to non-existent session ID | **CONFIRMED as compounding** | If frontend calls `PATCH` without first calling `POST`, it gets 404. Session creation and query execution are not atomic. |
| 5 | Multiple tabs overwrite each other | **NOT the primary issue** | Sessions are user-scoped and ID-keyed; concurrent tabs would only collide if sharing the same session_id. |
| 6 | WebSocket/SSE reconnect drops state | **RULED OUT** | No WebSocket/SSE implementation exists. Chat is pure HTTP request-response. |
| 7 | Debounce/throttle interval too long | **RULED OUT** | There is no debounce — there is no save mechanism at all on the query path. |
| 8 | Serialization issue / schema mismatch | **RULED OUT** | JSONB append via `messages || $1::jsonb` works correctly (verified in migration 007, tested in commit `570539c`). |

---

## Blast Radius

- **Directly affected:** DHIS2 Data tab chat (portal chat/query endpoint).
- **Same pattern, same bug:** The agency chat endpoint (`app/api/v1/agency/chat.py`) has the IDENTICAL architecture — it returns a `session_id` but never persists messages server-side. This was already documented as the "message-persistence gap" in the usage analytics audit (only 53 out of ~1247 messages persisted across the entire chatbot_platform).
- **Not affected:** Schema Sage wizard (`wizard.py:636`) — it explicitly calls `_save_session()` within its own flow.
- **The `chat_sessions` CRUD API itself is sound** — it's just never invoked from the hot path.

---

## Severity / Frequency

| Dimension | Assessment |
|-----------|-----------|
| **Severity** | **Total failure** — 100% message loss on the DHIS2 Data tab. No messages survive a page refresh or session timeout. |
| **Frequency** | Every single user interaction. Not intermittent. |
| **User impact** | Users cannot resume any prior analysis thread. Every visit starts from scratch. Session list is either empty or shows "New Chat" with 0 messages. |
| **Data loss** | Silent — no error surfaced to the user. Queries execute, answers display, but nothing is saved. |

---

## Existing Repair Opportunity

The persistence infrastructure **already exists and works**:
- `chat_sessions` table is migrated and indexed (migration 007).
- `PATCH /chat/sessions/{id}` correctly appends messages with JSONB concat.
- `GET /chat/sessions/{id}` correctly retrieves full message history.
- Auto-title generation works within PATCH.

**The fix is not "build" — it is "bridge."** The query endpoint needs to atomically persist both the user message and the assistant response to the `chat_sessions` table as part of its execution flow, rather than relying on the frontend to make a separate call.

---

## Noted, Not Fixed (Out of Scope)

1. `_SessionStore` in-memory eviction can still lose multi-turn context for sessions >1 hour or when >500 concurrent sessions exist. This is orthogonal to persistence but worth noting.
2. The `conversation_manager.py` in-memory store (`ConversationManager`) is used by the agency chat handler but also has no DB persistence — same pattern, same gap.
3. Ownership check in `get_session` does two DB roundtrips (lines 267-291) — could be combined into one query with `WHERE id = $1 AND user_id = $2`. Not a bug, just inefficiency.

---

## Phase 3 — Implementation & Verification

### What Changed

**File:** `services/ai/admin_chat/app/api/v1/portal/chat.py`

1. Added `_persist_chat_turn()` helper function that:
   - Accepts session_id, user_id, org_id, connection_id, user message, assistant message, and metadata
   - Checks if a session row exists in `chat_sessions` — if yes, appends the message pair; if no, creates the row with auto-generated title
   - Returns `None` on success or an error string on failure (never raises — graceful degradation)

2. Wired `_persist_chat_turn()` into all three return paths of `chat_query()`:
   - Success path: persists user question + assistant narrative
   - Query exception path: persists user question + error message
   - Query-returned-failure path: persists user question + error description

3. Added `persistence_error: Optional[str]` field to `Dhis2ChatQueryOut` response model so the frontend can detect and surface persistence failures (no silent data loss).

### Persistence Contract (for future agents)

- **Source of truth:** `chat_sessions` table in platform DB (PostgreSQL)
- **Write trigger:** Every successful response from `POST /chat/query` (synchronous, before HTTP response)
- **Session identity:** `session_id` field in request payload; if omitted, a UUID is generated and returned. The frontend must pass this ID back on subsequent turns.
- **Restore:** `GET /api/v1/portal/chat/sessions/{id}` returns full message history. `GET /api/v1/portal/chat/sessions` lists all user sessions by recency.
- **Failure mode:** If persistence fails, the query still returns data. The `persistence_error` field in the response is non-null, allowing the frontend to warn the user.

### Verification Steps

1. Send a query to `POST /chat/query` without a `session_id` → confirms a new session is created in DB
2. Send a follow-up query with the returned `session_id` → confirms messages are appended
3. Call `GET /chat/sessions` → confirms the session appears in the list with correct message count
4. Call `GET /chat/sessions/{id}` → confirms full message history is returned in order
5. Simulate server restart → confirms messages survive (they're in PostgreSQL, not memory)
6. Send a query that triggers an error → confirms the error turn is also persisted
