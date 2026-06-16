# DHIS2 NL Query Widget - Quick Start Guide

**For Frontend Developers**  
**Date**: 2026-06-12  
**Status**: ✅ **6/7 P0-P1 Requirements Ready**

---

## 🚀 You Can Start Now!

**Good news**: Almost all backend requirements are already implemented! The NL Query Widget can be integrated immediately with minor additions.

---

## ✅ READY TO USE (No Backend Changes Needed)

### 1. Metadata Search ✅

```typescript
// Search indicators
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/indicators?search=malaria&page_size=10

// Search data elements
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/data-elements?search=ANC&page_size=10

// Search org units
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units?search=Kaduna&page_size=10
```

**Response format:**
```json
{
  "items": [
    {
      "id": "fbfJHSPpUQD",
      "display_name": "Malaria cases confirmed"
    }
  ],
  "total": 5,
  "page": 1
}
```

⚠️ **Note**: Backend returns `items`, your spec expects `results`. Add adapter:
```typescript
const response = await fetch(url);
const data = await response.json();
return { results: data.items, total: data.total };
```

---

### 2. Analytics Query ✅

```typescript
POST /api/v1/portal/connection/dhis2/{connectionId}/analytics
{
  "dx": ["indicatorId1"],
  "pe": ["LAST_4_QUARTERS"],
  "ou": ["orgUnitId"]
}
```

**Response:**
```json
{
  "success": true,
  "columns": ["dx", "pe", "ou", "value"],
  "rows": [
    {
      "dx": "ANC 4th visit coverage",
      "pe": "2024Q1",
      "ou": "Gombe State",
      "value": "85.3"
    }
  ],
  "row_count": 1,
  "visualization_type": "line_chart"
}
```

---

### 3. Outlier Detection ✅

```typescript
POST /api/v1/portal/connection/dhis2/{connectionId}/outlier-detection
{
  "start_date": "2024-01-01",
  "end_date": "2024-12-31",
  "ou": ["orgUnitId"],
  "algorithm": "Z_SCORE",
  "threshold": 2.5,
  "max_results": 100
}
```

**Response:**
```json
{
  "success": true,
  "outlier_values": [
    {
      "de": "dataElementId",
      "de_name": "AEFI cases reported",
      "value": 150.0,
      "mean": 50.0,
      "z_score": 4.0,
      "followup": true
    }
  ],
  "total": 1
}
```

---

### 4. Validation Analysis ✅

```typescript
// Get validation rule groups
GET /api/v1/portal/connection/dhis2/{connectionId}/validation-rule-groups

// Run validation
POST /api/v1/portal/connection/dhis2/{connectionId}/validation-analysis
{
  "start_date": "2024-01-01",
  "end_date": "2024-12-31",
  "ou": "orgUnitId"
}
```

---

### 5. Connection Management ✅

```typescript
// List connections
GET /api/v1/portal/connection/dhis2

// Create connection
POST /api/v1/portal/connection/dhis2
{
  "display_name": "My DHIS2",
  "dhis2_url": "https://play.dhis2.org/40",
  "username": "admin",
  "password": "district"
}

// Test connection
POST /api/v1/portal/connection/dhis2/{id}/test
```

**Security**: Passwords are AES-256 encrypted server-side, never returned in responses.

---

### 6. Metadata Cache ✅

All metadata is automatically cached when a connection is created (30-60 seconds background task).

**Current cache for test connection:**
- 8 indicators
- 187 data elements
- 1,264 org units (5-level hierarchy)

---

## ⚠️ NEEDS SIMPLE ADDITIONS (2-3 Hours Work)

### 1. Cache Summary Endpoint

**Frontend needs:**
```typescript
GET /api/v1/portal/connection/dhis2/{id}/metadata/cache/summary

Response: {
  "indicator_count": 8,
  "data_element_count": 187,
  "org_unit_count": 1264,
  "cached_at": "2026-06-12T10:00:00Z"
}
```

**Backend task**: Add endpoint to `dhis2.py` (see implementation in `/opt/hiva/DHIS2_NLQ_BACKEND_STATUS.md`)

---

### 2. Sample Names for AI Context

**Frontend needs:**
```typescript
GET /api/v1/portal/connection/dhis2/{id}/metadata/cache/sample?type=indicators&limit=30

Response: {
  "names": [
    "ANC 1st visit",
    "ANC 4th visit coverage",
    "Malaria cases confirmed",
    ...
  ],
  "count": 30
}
```

**Purpose**: Inject sample indicator names into AI prompt for better query understanding.

**Backend task**: Add endpoint to `dhis2.py` (see implementation in `/opt/hiva/DHIS2_NLQ_BACKEND_STATUS.md`)

---

## 🔍 NEEDS INVESTIGATION

### AI Completion Endpoint (B1)

**Frontend needs:**
```typescript
POST /api/chat (or similar endpoint)
{
  "systemPrompt": "You are the HIVA DHIS2 inline query interpreter...",
  "messages": [
    { "role": "user", "content": "Show malaria indicators" }
  ],
  "responseFormat": "json",
  "maxTokens": 500,
  "temperature": 0,
  "stateless": true  // Don't store conversation history
}

Response: {
  "content": "{\"understood\": true, \"actions\": [...]}",
  "usage": { "inputTokens": 120, "outputTokens": 95 }
}
```

**Backend investigation needed:**
1. Check if `/api/v1/agency/chat/query` can be adapted
2. Look for existing LLM completion endpoints
3. Or create new endpoint: `/api/v1/portal/dhis2/nlq/interpret`

**Key requirements:**
- ✅ Custom system prompt per request
- ✅ Stateless (no conversation history)
- ✅ Temperature control (must be 0 for deterministic JSON)
- ✅ Token limits (500 max for efficiency)
- ✅ JSON response format

---

## ❌ OPTIONAL (Can Skip for MVP)

### NL Query Logging (B8)

Not required for functionality, only for analytics/improvement.

**If you want it:**
```typescript
POST /api/v1/portal/dhis2/nlq/log
{
  "connection_id": "uuid",
  "query": "Show malaria indicators",
  "parsed_actions": [...],
  "confidence": "high",
  "actions_succeeded": 3,
  "actions_failed": 0,
  "latency_ms": 1240
}
```

**Purpose**: Track what users ask to improve system prompts over time.

**Estimated effort**: 1-2 hours (create table + endpoint)

---

## 📋 Integration Checklist

### Phase 1: MVP (Use What's Ready)

- [x] Backend: Metadata search endpoints ready
- [x] Backend: Analytics/outlier/validation endpoints ready
- [x] Backend: Connection management ready
- [ ] Frontend: Integrate metadata search
- [ ] Frontend: Integrate analytics execution
- [ ] Frontend: Build action executor using existing endpoints
- [ ] Backend: Investigate/adapt AI completion endpoint for NL parsing

### Phase 2: Enhancements (Simple Additions)

- [ ] Backend: Add cache summary endpoint
- [ ] Backend: Add sample names endpoint
- [ ] Frontend: Use cache summary to check data availability
- [ ] Frontend: Inject sample names into AI prompt

### Phase 3: Analytics (Optional)

- [ ] Backend: Create NL query logging table
- [ ] Backend: Add logging endpoint
- [ ] Frontend: Log all queries for improvement

---

## 🧪 Test Connection Available

**Connection ID**: `52d9332c-b656-4c64-bc9b-c730ffa7c244`  
**Connection Name**: `indicatorStats`  
**DHIS2 Instance**: `https://dhis2.hiva.chat`  
**Data**: Gombe State health data

**Try it:**
```bash
# Search indicators
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/indicators?search=ANC" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"
```

---

## 💡 Recommended Approach

### Week 1: Use Existing Endpoints

Build the NL Query Widget using:
- Metadata search (ready)
- Analytics execution (ready)
- Manual action executor (frontend-only)

**Benefit**: Frontend can be developed and tested immediately without waiting for any backend changes.

### Week 2: Add AI Completion

Once AI endpoint is ready/adapted:
- Replace manual action executor with AI interpreter
- Inject sample names for better accuracy

### Week 3: Analytics & Polish

- Add logging
- Track usage patterns
- Improve system prompts based on real queries

---

## 📞 Need Help?

**All backend code**: `/opt/hiva/services/ai/admin_chat/`  
**API endpoints**: `/opt/hiva/services/ai/admin_chat/app/api/v1/portal/dhis2.py`  
**Complete reference**: `/opt/hiva/DHIS2_API_ENDPOINTS_REFERENCE.md`  
**Implementation status**: `/opt/hiva/DHIS2_NLQ_BACKEND_STATUS.md`

---

**Bottom Line**: The backend is **86% ready**. You can start building the NL Query Widget today using existing endpoints. Only the AI completion endpoint needs investigation/adaptation!
