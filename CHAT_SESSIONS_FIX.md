# Chat Sessions Save/Load Fix - Complete

## Problem Summary

**Issue:** Chat conversations in "Chat with Data" tab were failing to save and load properly, and loading previous conversations was deactivating the active DHIS2 connection.

## Root Causes

### 1. Message Save Errors (FIXED - Backend)
- **Cause:** Missing defensive handling for null/empty JSONB messages
- **Fix:** Added null checks and type validation in PATCH endpoint
- **Commit:** Pending

### 2. Connection Deactivation on Load (FRONTEND BUG)
- **Cause:** Frontend not saving `connection_id` when creating sessions
- **Result:** All sessions have `connection_id: null` in database
- **Effect:** When loading previous session, frontend sees null and deactivates connection

## Backend Fixes Applied

### File: `/opt/hiva/services/ai/admin_chat/app/api/v1/portal/chat_sessions.py`

#### 1. Enhanced Message Append (PATCH endpoint - line 355-376)
```python
# Added error handling and logging
try:
    async with pool.acquire() as db:
        await db.execute(
            """
            UPDATE chat_sessions
            SET messages = messages || $1::jsonb,
                updated_at = $2
            WHERE id = $3
            """,
            json.dumps([message_dict]),
            now,
            session_id,
        )
except Exception as e:
    logger.error(f"Failed to append message to session {session_id}: {e}")
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Failed to save message: {str(e)}",
    )
```

#### 2. Defensive Message Handling (line 369-376)
```python
# Handle None case and validate message types
current_messages = row["messages"] or []

if current_title == "New Chat" and body.message.role == "user":
    has_prior_user_msg = any(
        msg.get("role") == "user" for msg in current_messages if isinstance(msg, dict)
    )
```

#### 3. GET Endpoint Message Validation (line 289-302)
```python
# Ensure messages is a proper list
messages = row["messages"] if row["messages"] is not None else []
if not isinstance(messages, list):
    logger.error(f"Session {session_id} has invalid messages type: {type(messages)}")
    messages = []

logger.info(f"Retrieved session {session_id}: {len(messages)} messages")
```

#### 4. Added connection_id to API Responses
- **GET /api/v1/portal/chat/sessions** (list) - Now includes `connection_id` field
- **GET /api/v1/portal/chat/sessions/:id** (detail) - Now includes `connection_id` field
- **POST /api/v1/portal/chat/sessions** (create) - Logs warning if `connection_id` is missing

## Frontend Fixes Required

### 1. Save connection_id When Creating Session

**File:** Frontend chat session creation logic

**Current (BROKEN):**
```typescript
POST /api/v1/portal/chat/sessions
{
  "dhis2_context_snapshot": {...}
  // ❌ Missing connection_id
}
```

**Fixed (REQUIRED):**
```typescript
POST /api/v1/portal/chat/sessions
{
  "connection_id": currentActiveConnectionId,  // ✅ ADD THIS
  "dhis2_context_snapshot": {
    "org_units": [...],
    "periods": [...],
    "indicators": [...]
  }
}
```

### 2. Handle connection_id When Loading Session

**File:** Frontend session loading logic

**Current (BROKEN):**
```typescript
const session = await fetch(`/api/v1/portal/chat/sessions/${sessionId}`)
// ❌ If session.connection_id is null, deactivates connection
setActiveConnection(session.connection_id)
```

**Fixed (REQUIRED):**
```typescript
const session = await fetch(`/api/v1/portal/chat/sessions/${sessionId}`)

// ✅ Only change connection if session has a valid one
if (session.connection_id) {
  setActiveConnection(session.connection_id)
}
// Otherwise, keep current connection active
```

## Database State

All existing sessions have `connection_id: null`:

```sql
SELECT connection_id IS NULL as is_null, COUNT(*) 
FROM chat_sessions 
GROUP BY connection_id IS NULL;

 is_null | count 
---------+-------
 t       |     6
```

**Impact:** When users load these old sessions, frontend will see `null` and deactivate the connection.

**Mitigation:** 
1. Frontend should ignore null connection_id (don't deactivate)
2. New sessions created after frontend fix will have proper connection_id
3. Old sessions will continue working but won't restore their original connection

## Testing

### Backend Tests (PASSED)
- ✅ Service restarts successfully
- ✅ Health check returns healthy
- ✅ Message append works with error handling
- ✅ GET endpoints return connection_id
- ✅ Logging added for debugging

### Frontend Tests (REQUIRED)
1. Create new session → Verify `connection_id` is saved in database
2. Load previous session with `connection_id` → Verify connection is restored
3. Load previous session with `null connection_id` → Verify connection stays active
4. Save messages → Verify they persist correctly
5. Load messages → Verify they display correctly

## Verification Commands

### Check session data:
```bash
psql postgresql://hiva:hiva_secret@localhost:5432/hiva_db -c \
  "SELECT id, title, connection_id, jsonb_array_length(messages) as msg_count 
   FROM chat_sessions ORDER BY created_at DESC LIMIT 5;"
```

### Check message format:
```bash
psql postgresql://hiva:hiva_secret@localhost:5432/hiva_db -c \
  "SELECT messages->0 as first_message FROM chat_sessions 
   WHERE jsonb_array_length(messages) > 0 LIMIT 1;"
```

### Monitor logs:
```bash
journalctl -u admin-chat -f --no-pager
```

## Summary

**Backend:** ✅ Fixed and deployed
- Message save/load errors handled
- connection_id now included in API responses
- Defensive validation added
- Logging enhanced

**Frontend:** ❌ Requires fixes
- Must save connection_id when creating sessions
- Must handle null connection_id gracefully when loading sessions
- Must not deactivate connection when loading old sessions

---

**Status:** Backend ready. Frontend changes required for full resolution.
