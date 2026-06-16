# DHIS2 Frontend API Corrections

**Date**: 2026-06-12  
**Issue**: Frontend using incorrect endpoint paths and parameter names

---

## ❌ Frontend Errors

### Error 1: Wrong Sample Endpoint Path

**Frontend is calling:**
```
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/cache?endpoint=sample&type=org_units&limit=10
```

**Correct endpoint:**
```
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/cache/sample?type=org-units&limit=10
```

**Changes needed:**
1. Remove `?endpoint=sample` query parameter
2. Add `/sample` to the path
3. Change `type=org_units` to `type=org-units` (use hyphens, not underscores)

---

## ✅ Correct API Endpoints

### 1. Get Cache Summary
```typescript
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/cache/summary
```

**Response:**
```json
{
  "indicator_count": 8,
  "data_element_count": 187,
  "org_unit_count": 1264,
  "cached_at": "2026-06-12T10:00:00Z"
}
```

---

### 2. Get Sample Names
```typescript
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/cache/sample?type={type}&limit={limit}
```

**Parameters:**
- `type` (required): One of `indicators`, `data-elements`, `org-units` (use hyphens!)
- `limit` (optional, default=30, max=100): Number of samples

**Example:**
```bash
GET /api/v1/portal/connection/dhis2/52d9332c.../metadata/cache/sample?type=indicators&limit=30
```

**Response:**
```json
{
  "names": [
    "ANC 1st visit",
    "Malaria cases confirmed",
    "BCG coverage"
  ],
  "count": 30,
  "type": "indicators"
}
```

---

### 3. Search Indicators
```typescript
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/indicators?search={search}&page={page}&page_size={pageSize}
```

**Parameters:**
- `search` (optional): Multi-word search (space or comma-separated)
- `page` (optional, default=1)
- `page_size` (optional, default=50, max=200)

**Search format:**
Frontend can send search terms in any of these formats:
- `search=percentage deliveries skilled birth attendant` (spaces)
- `search=percentage, deliveries, skilled, birth, attendant` (commas)
- `search=percentage,deliveries,skilled` (commas without spaces)

Backend will tokenize and apply as AND conditions.

**Example:**
```bash
GET /metadata/indicators?search=percentage+deliveries+skilled&page=1&page_size=10
```

**Response:**
```json
{
  "items": [
    {
      "id": "DD480KjzWyI",
      "display_name": "Percentage of deliveries taken by a skilled birth attendant"
    }
  ],
  "total": 1,
  "page": 1
}
```

---

### 4. Search Data Elements
```typescript
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/data-elements?search={search}&page={page}&page_size={pageSize}
```

Same parameters and behavior as indicators endpoint.

---

### 5. Search Org Units
```typescript
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units?search={search}&parent_id={parentId}&level={level}&page={page}&page_size={pageSize}
```

**Parameters:**
- `search` (optional): Multi-word search
- `parent_id` (optional): 
  - `ROOT` or `null` → Get root-level org units
  - `{uid}` → Get children of specific org unit
- `level` (optional): Filter by level (1=State, 2=LGA, etc.)
- `page` (optional, default=1)
- `page_size` (optional, default=50, max=200)

**Response:**
```json
{
  "items": [
    {
      "id": "O6uvpzGd5pu",
      "display_name": "Gombe State",
      "level": 1,
      "parent_id": null,
      "has_children": true
    }
  ],
  "total": 1,
  "page": 1
}
```

---

## 🔧 Frontend Code Changes Needed

### Change 1: Fix Sample Endpoint Call

**Before (WRONG):**
```typescript
const url = `/api/v1/portal/connection/dhis2/${connectionId}/metadata/cache?endpoint=sample&type=org_units&limit=10`;
```

**After (CORRECT):**
```typescript
const url = `/api/v1/portal/connection/dhis2/${connectionId}/metadata/cache/sample?type=org-units&limit=${limit}`;
```

---

### Change 2: Type Parameter Format

**Before (WRONG):**
```typescript
type: 'org_units'      // Underscore
type: 'data_elements'  // Underscore
```

**After (CORRECT):**
```typescript
type: 'org-units'      // Hyphen
type: 'data-elements'  // Hyphen
type: 'indicators'     // No change
```

---

### Change 3: Search Parameter Format

Frontend can continue sending search as-is. Backend now handles:
- Space-separated: `"percentage deliveries skilled"`
- Comma-separated: `"percentage, deliveries, skilled"`
- Mixed: `"percentage, deliveries skilled"`

**Current code (probably fine):**
```typescript
const searchTerms = userInput.split(/\s+/).join(', ');
const url = `/metadata/indicators?search=${encodeURIComponent(searchTerms)}`;
```

**Alternative (simpler):**
```typescript
// Just send raw user input - backend handles tokenization
const url = `/metadata/indicators?search=${encodeURIComponent(userInput)}`;
```

---

## 📝 Complete Example Flow

```typescript
// 1. Check cache availability
const summary = await fetch(
  `/api/v1/portal/connection/dhis2/${connectionId}/metadata/cache/summary`,
  { headers: { Authorization: `Bearer ${token}` } }
).then(r => r.json());

console.log(`${summary.indicator_count} indicators cached`);

// 2. Get sample indicator names for AI context
const samples = await fetch(
  `/api/v1/portal/connection/dhis2/${connectionId}/metadata/cache/sample?type=indicators&limit=30`,
  { headers: { Authorization: `Bearer ${token}` } }
).then(r => r.json());

console.log(`Sample indicators: ${samples.names.join(', ')}`);

// 3. Search for indicators
const userSearch = "percentage deliveries skilled birth attendant";
const results = await fetch(
  `/api/v1/portal/connection/dhis2/${connectionId}/metadata/indicators?search=${encodeURIComponent(userSearch)}&page=1&page_size=10`,
  { headers: { Authorization: `Bearer ${token}` } }
).then(r => r.json());

console.log(`Found ${results.total} indicators`);
results.items.forEach(item => {
  console.log(`- ${item.display_name} (${item.id})`);
});
```

---

## 🐛 Common Mistakes to Avoid

### Mistake 1: Using query param instead of path segment
```typescript
// ❌ WRONG
/metadata/cache?endpoint=sample&type=indicators

// ✅ CORRECT
/metadata/cache/sample?type=indicators
```

### Mistake 2: Underscore instead of hyphen in type
```typescript
// ❌ WRONG
?type=org_units
?type=data_elements

// ✅ CORRECT
?type=org-units
?type=data-elements
```

### Mistake 3: Treating 400/500 errors as "no results"
```typescript
// ❌ WRONG
try {
  const results = await fetch(url);
  if (!results.ok) {
    showMessage("No results found");
  }
} catch (e) {
  // Silent failure
}

// ✅ CORRECT
try {
  const response = await fetch(url);
  if (!response.ok) {
    const error = await response.json();
    console.error("API error:", error.detail);
    showError(`Search failed: ${error.detail}`);
    return;
  }
  const results = await response.json();
  if (results.total === 0) {
    showMessage("No results found");
  }
} catch (e) {
  console.error("Network error:", e);
  showError("Failed to connect to server");
}
```

---

## 📊 HTTP Status Codes

| Code | Meaning | Likely Cause |
|------|---------|--------------|
| 200 | Success | Valid request, may have 0 results |
| 400 | Bad Request | Invalid parameter (e.g., wrong type value) |
| 403 | Forbidden | Connection not found or doesn't belong to org |
| 500 | Internal Server Error | Backend bug (should not happen in production) |
| 503 | Service Unavailable | Database unavailable |

---

## ✅ Testing Commands

```bash
# Set your connection ID and JWT token
CONN_ID="52d9332c-b656-4c64-bc9b-c730ffa7c244"
TOKEN="your_jwt_token"

# Test cache summary
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/$CONN_ID/metadata/cache/summary" \
  -H "Authorization: Bearer $TOKEN"

# Test sample indicators
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/$CONN_ID/metadata/cache/sample?type=indicators&limit=10" \
  -H "Authorization: Bearer $TOKEN"

# Test sample org units (use hyphen!)
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/$CONN_ID/metadata/cache/sample?type=org-units&limit=10" \
  -H "Authorization: Bearer $TOKEN"

# Test indicator search
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/$CONN_ID/metadata/indicators?search=percentage%20deliveries%20skilled" \
  -H "Authorization: Bearer $TOKEN"
```

---

## 📚 Related Documentation

- **Full API Reference**: `/opt/hiva/DHIS2_B1_IMPLEMENTATION_COMPLETE.md`
- **Search Fix Details**: `/opt/hiva/DHIS2_SEARCH_TOKENIZATION_FIX.md`
- **Quick Start Guide**: `/opt/hiva/DHIS2_NLQ_QUICK_START.md`

---

**Last Updated**: 2026-06-12  
**Status**: Backend endpoints correct, frontend needs parameter fixes
