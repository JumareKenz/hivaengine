# Frontend Integration Guide - DHIS2 Metadata Dropdowns

**Date**: 2026-06-12  
**Backend Service**: Admin Chat (Port 8001)  
**Connection ID**: `52d9332c-b656-4c64-bc9b-c730ffa7c244`  
**Connection Name**: `indicatorStats`

---

## 🎯 Problem Statement

The DHIS2 "Chat with Data" page shows:
- ❌ **Org Units dropdown**: Empty (should show 1,264 items)
- ❌ **Data Elements dropdown**: Not visible or empty (should show 187 items)
- ⚠️ **Indicators dropdown**: May work but needs verification (should show 8 items)

---

## ✅ Backend Status (All Fixed)

### API Endpoints Available

All three metadata endpoints are **live and working**:

1. ✅ **Indicators**
   ```
   GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/indicators
   ```

2. ✅ **Organization Units**
   ```
   GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units
   ```

3. ✅ **Data Elements** (NEW - just added)
   ```
   GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/data-elements
   ```

### Data Available in Cache

| Metadata Type | Count | Status |
|--------------|-------|--------|
| Indicators | 8 | ✅ Cached |
| Data Elements | 187 | ✅ Cached |
| Organization Units | 1,264 | ✅ Cached |

---

## 🔧 Frontend Changes Required

### 1. API Client Configuration

Check if your DHIS2 API client has all three endpoints:

```typescript
// File: services/dhis2API.ts or similar

const DHIS2_METADATA_BASE = '/api/v1/portal/connection/dhis2';

export const dhis2API = {
  // ✅ This should already exist
  getIndicators: async (connectionId: string, params?: MetadataParams) => {
    const qs = new URLSearchParams({
      page: String(params?.page || 1),
      page_size: String(params?.pageSize || 50),
      ...(params?.search && { search: params.search })
    });
    
    const response = await fetch(
      `${DHIS2_METADATA_BASE}/${connectionId}/metadata/indicators?${qs}`,
      { headers: getAuthHeaders() }
    );
    
    if (!response.ok) throw new Error(`Failed to fetch indicators: ${response.status}`);
    return response.json(); // Returns { items: [...], total: N, page: N }
  },

  // ✅ This should already exist
  getOrgUnits: async (connectionId: string, params?: MetadataParams) => {
    const qs = new URLSearchParams({
      page: String(params?.page || 1),
      page_size: String(params?.pageSize || 50),
      ...(params?.search && { search: params.search })
    });
    
    const response = await fetch(
      `${DHIS2_METADATA_BASE}/${connectionId}/metadata/org-units?${qs}`,
      { headers: getAuthHeaders() }
    );
    
    if (!response.ok) throw new Error(`Failed to fetch org units: ${response.status}`);
    return response.json(); // Returns { items: [...], total: N, page: N }
  },

  // ⚠️ ADD THIS - Data Elements endpoint (NEW)
  getDataElements: async (connectionId: string, params?: MetadataParams) => {
    const qs = new URLSearchParams({
      page: String(params?.page || 1),
      page_size: String(params?.pageSize || 50),
      ...(params?.search && { search: params.search })
    });
    
    const response = await fetch(
      `${DHIS2_METADATA_BASE}/${connectionId}/metadata/data-elements?${qs}`,
      { headers: getAuthHeaders() }
    );
    
    if (!response.ok) throw new Error(`Failed to fetch data elements: ${response.status}`);
    return response.json(); // Returns { items: [...], total: N, page: N }
  }
};

interface MetadataParams {
  page?: number;
  pageSize?: number;
  search?: string;
}

function getAuthHeaders() {
  const token = localStorage.getItem('auth_token'); // or wherever you store JWT
  return {
    'Authorization': `Bearer ${token}`,
    'Content-Type': 'application/json'
  };
}
```

---

### 2. Expected Response Format

All three endpoints return the **same structure**:

```typescript
interface MetadataResponse<T> {
  items: T[];
  total: number;
  page: number;
}

// Indicators
interface IndicatorItem {
  id: string;          // DHIS2 UID (e.g., "WZQ4RLWxR16")
  display_name: string; // Human-readable name
  program?: string;     // Optional program reference
}

// Organization Units
interface OrgUnitItem {
  id: string;          // DHIS2 UID (e.g., "OU001")
  display_name: string; // Human-readable name (e.g., "Gombe State")
  level?: number;       // Hierarchy level: 1=State, 2=LGA, 3=Ward, 4=Community, 5=Facility
}

// Data Elements
interface DataElementItem {
  id: string;          // DHIS2 UID (e.g., "jNGq7plF042")
  display_name: string; // Human-readable name (e.g., "AEFI cases reported")
  value_type?: string;  // "NUMBER", "BOOLEAN", "AGE", etc.
}
```

---

### 3. Example API Responses

#### Indicators (8 total)
```json
{
  "items": [
    {
      "id": "WZQ4RLWxR16",
      "display_name": "Percentage Children 0-59 months weighing below bottom-line",
      "program": null
    },
    {
      "id": "u7JAzixbGnC",
      "display_name": "Percentage children under one year of age who have received third dose of pentavalent vaccine",
      "program": null
    }
  ],
  "total": 8,
  "page": 1
}
```

#### Organization Units (1,264 total)
```json
{
  "items": [
    {
      "id": "OU001",
      "display_name": "Gombe State",
      "level": 1
    },
    {
      "id": "OU002",
      "display_name": "Akko Local Government Area",
      "level": 2
    },
    {
      "id": "OU004",
      "display_name": "Akko Ward",
      "level": 3
    }
  ],
  "total": 1264,
  "page": 1
}
```

#### Data Elements (187 total)
```json
{
  "items": [
    {
      "id": "jNGq7plF042",
      "display_name": "AEFI cases reported",
      "value_type": "NUMBER"
    },
    {
      "id": "pJj6ATnBhic",
      "display_name": "ANC Hepatitis B case referred for treatment",
      "value_type": "NUMBER"
    }
  ],
  "total": 187,
  "page": 1
}
```

---

### 4. React Component Pattern

Here's how the Chat with Data page should fetch and display metadata:

```typescript
// File: pages/ChatWithData.tsx or similar

import { useState, useEffect } from 'react';
import { dhis2API } from '@/services/dhis2API';

function ChatWithData() {
  const [selectedConnection, setSelectedConnection] = useState<string>('');
  const [indicators, setIndicators] = useState<IndicatorItem[]>([]);
  const [dataElements, setDataElements] = useState<DataElementItem[]>([]);
  const [orgUnits, setOrgUnits] = useState<OrgUnitItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // When connection is selected, fetch all metadata
  useEffect(() => {
    if (!selectedConnection) return;

    const fetchMetadata = async () => {
      setLoading(true);
      setError(null);

      try {
        // Fetch all three in parallel
        const [indicatorsRes, dataElementsRes, orgUnitsRes] = await Promise.all([
          dhis2API.getIndicators(selectedConnection, { pageSize: 100 }),
          dhis2API.getDataElements(selectedConnection, { pageSize: 200 }),
          dhis2API.getOrgUnits(selectedConnection, { pageSize: 100 })
        ]);

        console.log('📊 Indicators loaded:', indicatorsRes.total);
        console.log('📋 Data Elements loaded:', dataElementsRes.total);
        console.log('🏢 Org Units loaded:', orgUnitsRes.total);

        setIndicators(indicatorsRes.items);
        setDataElements(dataElementsRes.items);
        setOrgUnits(orgUnitsRes.items);
      } catch (err) {
        console.error('Failed to load metadata:', err);
        setError(err instanceof Error ? err.message : 'Failed to load metadata');
      } finally {
        setLoading(false);
      }
    };

    fetchMetadata();
  }, [selectedConnection]);

  return (
    <div className="chat-with-data">
      {/* Connection selector */}
      <select 
        value={selectedConnection} 
        onChange={(e) => setSelectedConnection(e.target.value)}
      >
        <option value="">Select DHIS2 Connection...</option>
        <option value="52d9332c-b656-4c64-bc9b-c730ffa7c244">
          indicatorStats (active)
        </option>
      </select>

      {loading && <div>Loading metadata...</div>}
      {error && <div className="error">Error: {error}</div>}

      {selectedConnection && !loading && (
        <>
          {/* Indicators Dropdown */}
          <div className="dropdown">
            <label>Indicators ({indicators.length})</label>
            <select>
              <option value="">Select indicator...</option>
              {indicators.map((ind) => (
                <option key={ind.id} value={ind.id}>
                  {ind.display_name}
                </option>
              ))}
            </select>
          </div>

          {/* Data Elements Dropdown */}
          <div className="dropdown">
            <label>Data Elements ({dataElements.length})</label>
            <select>
              <option value="">Select data element...</option>
              {dataElements.map((de) => (
                <option key={de.id} value={de.id}>
                  {de.display_name}
                </option>
              ))}
            </select>
          </div>

          {/* Org Units Dropdown */}
          <div className="dropdown">
            <label>Organization Units ({orgUnits.length})</label>
            <select>
              <option value="">Select org unit...</option>
              {orgUnits.map((ou) => (
                <option key={ou.id} value={ou.id}>
                  {'  '.repeat((ou.level || 1) - 1)}{ou.display_name}
                </option>
              ))}
            </select>
          </div>
        </>
      )}
    </div>
  );
}
```

---

### 5. Common Issues & Fixes

#### Issue 1: "Items is undefined" or "Cannot read property 'map' of undefined"

**Cause**: Frontend expects `res.items` but backend might be returning a different structure.

**Check**:
```typescript
const response = await dhis2API.getIndicators(connectionId);
console.log('Raw response:', response);
// Should log: { items: [...], total: 8, page: 1 }

// If it logs something else, update your API client
```

**Fix**: Make sure you're returning `response.json()` and accessing `.items`:
```typescript
const data = await dhis2API.getIndicators(connectionId);
setIndicators(data.items); // ✅ Correct
// NOT: setIndicators(data) ❌
```

---

#### Issue 2: Org Units dropdown is empty

**Possible causes**:

1. **Wrong endpoint URL** - Check for typo:
   ```
   ✅ /metadata/org-units (with hyphen)
   ❌ /metadata/orgunits (no hyphen)
   ```

2. **Response not awaited**:
   ```typescript
   ❌ const data = dhis2API.getOrgUnits(connId);
   ✅ const data = await dhis2API.getOrgUnits(connId);
   ```

3. **Auth token missing**:
   ```typescript
   // Check browser DevTools → Network tab
   // Request headers should include:
   Authorization: Bearer eyJ0eXAiOiJKV1QiLCJhbGc...
   ```

4. **CORS issue** - Check browser console for CORS errors

---

#### Issue 3: Data Elements dropdown not visible

**Cause**: Frontend code doesn't have the data elements dropdown implemented yet.

**Fix**: Add the dropdown component (see React example above)

---

#### Issue 4: Empty dropdowns after selecting connection

**Debug steps**:

1. **Open browser DevTools → Console**
2. **Select the connection**
3. **Check for API calls in Network tab**:
   ```
   GET /api/v1/portal/connection/dhis2/{id}/metadata/indicators?page=1&page_size=50
   GET /api/v1/portal/connection/dhis2/{id}/metadata/org-units?page=1&page_size=50
   GET /api/v1/portal/connection/dhis2/{id}/metadata/data-elements?page=1&page_size=50
   ```

4. **Check response status**:
   - `200 OK` → Good! Check response body
   - `401 Unauthorized` → Auth token issue
   - `403 Forbidden` → Wrong org_id in token
   - `404 Not Found` → Wrong connection ID or URL typo
   - `503 Service Unavailable` → Backend service down

5. **Check response body** (should match format above):
   ```json
   {
     "items": [...],
     "total": 187,
     "page": 1
   }
   ```

---

### 6. Search/Filter Implementation

All endpoints support search via `?search=query`:

```typescript
// Search indicators
const results = await dhis2API.getIndicators(connectionId, { 
  search: 'delivery',
  pageSize: 50 
});
// Returns only indicators with "delivery" in name or code

// Search data elements
const results = await dhis2API.getDataElements(connectionId, { 
  search: 'ANC',
  pageSize: 50 
});
// Returns only data elements with "ANC" in name or code

// Search org units
const results = await dhis2API.getOrgUnits(connectionId, { 
  search: 'Akko',
  pageSize: 50 
});
// Returns only org units with "Akko" in name or code
```

**Example with search input**:
```typescript
const [searchTerm, setSearchTerm] = useState('');

// Debounced search
useEffect(() => {
  const timer = setTimeout(() => {
    if (searchTerm) {
      dhis2API.getIndicators(selectedConnection, { 
        search: searchTerm,
        pageSize: 50 
      }).then((data) => setIndicators(data.items));
    }
  }, 300);

  return () => clearTimeout(timer);
}, [searchTerm, selectedConnection]);

// UI
<input 
  type="text"
  placeholder="Search indicators..."
  value={searchTerm}
  onChange={(e) => setSearchTerm(e.target.value)}
/>
```

---

### 7. Pagination

For large datasets (especially org units with 1,264 items):

```typescript
const [page, setPage] = useState(1);
const pageSize = 50;

const loadMore = async () => {
  const data = await dhis2API.getOrgUnits(selectedConnection, {
    page: page + 1,
    pageSize
  });
  
  setOrgUnits(prev => [...prev, ...data.items]); // Append
  setPage(page + 1);
};

// Or load all at once (for dropdowns)
const loadAll = async () => {
  const data = await dhis2API.getOrgUnits(selectedConnection, {
    page: 1,
    pageSize: 200 // Max allowed is 200 per request
  });
  setOrgUnits(data.items);
};
```

---

## 📋 Testing Checklist

Use this checklist to verify everything works:

### Backend (Already Done ✅)
- [x] Indicators endpoint exists and returns data
- [x] Org units endpoint exists and returns data
- [x] Data elements endpoint exists and returns data
- [x] All endpoints require authentication
- [x] Cache tables populated with real DHIS2 data

### Frontend (Your Task)
- [ ] API client has all three endpoint functions
- [ ] Auth headers (JWT token) included in requests
- [ ] Connection selector shows `indicatorStats` connection
- [ ] Selecting connection triggers metadata fetch
- [ ] Indicators dropdown shows 8 items
- [ ] Data elements dropdown shows 187 items
- [ ] Org units dropdown shows 1,264 items
- [ ] Search/filter works for each dropdown
- [ ] Loading states shown while fetching
- [ ] Error messages shown if fetch fails
- [ ] Console logs show API responses

---

## 🚨 Quick Debug Commands

Run these in browser console after selecting connection:

```javascript
// Check if API calls are being made
console.log('Network tab:', 'Check for 3 API calls to /metadata/*');

// Manually test API
const token = localStorage.getItem('auth_token'); // or your token location
const connId = '52d9332c-b656-4c64-bc9b-c730ffa7c244';

// Test indicators
fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/indicators?page=1&page_size=10`, {
  headers: { 'Authorization': `Bearer ${token}` }
})
.then(r => r.json())
.then(d => console.log('📊 Indicators:', d));

// Test data elements
fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/data-elements?page=1&page_size=10`, {
  headers: { 'Authorization': `Bearer ${token}` }
})
.then(r => r.json())
.then(d => console.log('📋 Data Elements:', d));

// Test org units
fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/org-units?page=1&page_size=10`, {
  headers: { 'Authorization': `Bearer ${token}` }
})
.then(r => r.json())
.then(d => console.log('🏢 Org Units:', d));
```

Expected output:
```
📊 Indicators: { items: [...], total: 8, page: 1 }
📋 Data Elements: { items: [...], total: 187, page: 1 }
🏢 Org Units: { items: [...], total: 1264, page: 1 }
```

---

## 📞 Support

If dropdowns are still empty after implementing above:

1. **Share browser console logs** (errors, API responses)
2. **Share Network tab screenshot** (showing the 3 API calls)
3. **Share code snippet** of your metadata fetching logic
4. **Confirm connection ID** being used in frontend

---

**Backend Ready**: ✅  
**Frontend Action Required**: See checklist above  
**Expected Result**: All 3 dropdowns populate with real DHIS2 data
