# DHIS2 API Endpoints - Complete Reference

**Service**: Admin Chat (Port 8001)  
**Base URL**: `/api/v1/portal/connection/dhis2/{connectionId}`  
**Auth**: All endpoints require JWT token in `Authorization: Bearer {token}` header  
**Connection ID**: `52d9332c-b656-4c64-bc9b-c730ffa7c244` (indicatorStats)

---

## ✅ All Endpoints Status

| Endpoint | Method | Status | Purpose |
|----------|--------|--------|---------|
| `/metadata/indicators` | GET | ✅ Live | List indicators |
| `/metadata/data-elements` | GET | ✅ Live | List data elements |
| `/metadata/org-units` | GET | ✅ Live | List org units (hierarchical) |
| `/analytics` | POST | ✅ Live | Execute analytics query |
| `/outlier-detection` | POST | ✅ Live | Detect outliers |
| `/validation-rule-groups` | GET | ✅ Live | List validation rules |
| `/validation-analysis` | POST | ✅ Live | Run validation analysis |

---

## 📋 Metadata Endpoints (GET)

### 1. Get Indicators

```http
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/indicators
```

**Query Parameters:**
- `search` (optional): Filter by display name (case-insensitive)
- `page` (optional, default=1): Page number
- `page_size` (optional, default=50, max=200): Items per page

**Response:**
```json
{
  "items": [
    {
      "id": "WZQ4RLWxR16",
      "display_name": "Percentage Children 0-59 months weighing below bottom-line",
      "program": null
    }
  ],
  "total": 8,
  "page": 1
}
```

**Example:**
```bash
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/indicators?page=1&page_size=10" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"
```

---

### 2. Get Data Elements

```http
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/data-elements
```

**Query Parameters:**
- `search` (optional): Filter by display name (case-insensitive)
- `page` (optional, default=1): Page number
- `page_size` (optional, default=50, max=200): Items per page

**Response:**
```json
{
  "items": [
    {
      "id": "jNGq7plF042",
      "display_name": "AEFI cases reported",
      "value_type": "NUMBER"
    }
  ],
  "total": 187,
  "page": 1
}
```

**Example:**
```bash
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/data-elements?search=ANC&page_size=50" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"
```

---

### 3. Get Organization Units (Hierarchical)

```http
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units
```

**Query Parameters:**
- `parent_id` (optional): Get children of specific org unit
  - `parent_id=ROOT` or `parent_id=NULL`: Get root level org units
  - `parent_id={uid}`: Get children of specific org unit
- `level` (optional): Filter by level (1=State, 2=LGA, 3=Ward, 4=Community, 5=Facility)
- `search` (optional): Search across all levels
- `page` (optional, default=1): Page number
- `page_size` (optional, default=50, max=200): Items per page

**Response:**
```json
{
  "items": [
    {
      "id": "MkrYwuQL000",
      "display_name": "go Gombe State",
      "level": 1,
      "parent_id": null,
      "has_children": true
    }
  ],
  "total": 1264,
  "page": 1
}
```

**Examples:**
```bash
# Get root org units
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/org-units?parent_id=ROOT" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"

# Get children of Gombe State
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/org-units?parent_id=MkrYwuQL000" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"

# Get all LGAs (level 2)
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/org-units?level=2" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"

# Search for "Akko"
curl "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/org-units?search=Akko" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"
```

---

## 📊 Analytics Endpoints (POST)

### 4. Execute Analytics Query

```http
POST /api/v1/portal/connection/dhis2/{connectionId}/analytics
```

**Request Body:**
```json
{
  "dx": ["WZQ4RLWxR16"],           // Indicator/data element UIDs
  "pe": ["202401", "202402"],      // Period codes (YYYYMM, YYYYQ1, etc.)
  "ou": ["MkrYwuQL000"]            // Org unit UIDs or keywords
}
```

**Response:**
```json
{
  "success": true,
  "columns": ["dx", "pe", "ou", "value"],
  "rows": [
    {
      "dx": "Percentage Children 0-59 months weighing below bottom-line",
      "pe": "202401",
      "ou": "go Gombe State",
      "value": "15.3"
    }
  ],
  "row_count": 1,
  "visualization_type": "table"
}
```

**Example:**
```bash
curl -X POST "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/analytics" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "dx": ["WZQ4RLWxR16"],
    "pe": ["202401"],
    "ou": ["MkrYwuQL000"]
  }'
```

---

### 5. Outlier Detection

```http
POST /api/v1/portal/connection/dhis2/{connectionId}/outlier-detection
```

**⚠️ Important**: This is a **POST** request, not GET!

**Request Body:**
```json
{
  "start_date": "2024-01-01",     // YYYY-MM-DD
  "end_date": "2024-12-31",        // YYYY-MM-DD
  "ou": ["MkrYwuQL000"],          // Org unit UIDs
  "algorithm": "Z_SCORE",          // Z_SCORE | MOD_Z_SCORE | MIN_MAX
  "threshold": 2.5,                // Standard deviations threshold
  "ds": ["dataset_uid"],           // Optional: Data set IDs
  "de": ["data_element_uid"],      // Optional: Data element IDs
  "max_results": 500               // Max outliers to return
}
```

**Response:**
```json
{
  "success": true,
  "outlier_values": [
    {
      "de": "jNGq7plF042",
      "de_name": "AEFI cases reported",
      "pe": "202401",
      "ou": "MkrYwuQL001",
      "ou_name": "go Akko Local Government Area",
      "value": 150.0,
      "mean": 50.0,
      "std_dev": 25.0,
      "z_score": 4.0,
      "lower_bound": 0.0,
      "upper_bound": 112.5,
      "followup": true
    }
  ],
  "total": 1
}
```

**Example:**
```bash
curl -X POST "https://api.hiva.chat/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/outlier-detection" \
  -H "Authorization: Bearer YOUR_JWT_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "start_date": "2024-01-01",
    "end_date": "2024-12-31",
    "ou": ["MkrYwuQL000"],
    "algorithm": "Z_SCORE",
    "threshold": 2.5,
    "max_results": 100
  }'
```

---

### 6. Get Validation Rule Groups

```http
GET /api/v1/portal/connection/dhis2/{connectionId}/validation-rule-groups
```

**Response:**
```json
{
  "success": true,
  "groups": [
    {
      "id": "vrg_001",
      "name": "ANC Data Validation",
      "validation_rules": [
        {
          "id": "vr_001",
          "name": "ANC 1st visit <= Total ANC visits",
          "description": "First ANC visit count must not exceed total visits",
          "importance": "HIGH",
          "left_side": {
            "expression": "#{anc_1st_visit}",
            "description": "ANC 1st visit count"
          },
          "operator": "<=",
          "right_side": {
            "expression": "#{total_anc_visits}",
            "description": "Total ANC visits"
          }
        }
      ]
    }
  ],
  "total": 1
}
```

---

### 7. Run Validation Analysis

```http
POST /api/v1/portal/connection/dhis2/{connectionId}/validation-analysis
```

**Request Body:**
```json
{
  "start_date": "2024-01-01",
  "end_date": "2024-12-31",
  "ou": "MkrYwuQL000",              // Single org unit UID
  "vrg": ["vrg_001"],                // Optional: Validation rule group IDs
  "send_notifications": false,
  "persist": false
}
```

**Response:**
```json
{
  "success": true,
  "violations": [
    {
      "validation_rule": {
        "id": "vr_001",
        "name": "ANC 1st visit <= Total ANC visits",
        "operator": "<=",
        "left_side": {
          "expression": "#{anc_1st_visit}"
        },
        "right_side": {
          "expression": "#{total_anc_visits}"
        }
      },
      "period": "202401",
      "organisation_unit": "MkrYwuQL001",
      "left_side_value": 150.0,
      "right_side_value": 100.0
    }
  ],
  "total": 1
}
```

---

## 🔧 Common Issues & Solutions

### Issue 1: 404 Not Found on Outlier Detection

**Cause**: Using GET instead of POST

**Fix**:
```javascript
// ❌ Wrong
fetch('/api/v1/portal/connection/dhis2/{id}/outlier-detection')

// ✅ Correct
fetch('/api/v1/portal/connection/dhis2/{id}/outlier-detection', {
  method: 'POST',
  headers: {
    'Authorization': `Bearer ${token}`,
    'Content-Type': 'application/json'
  },
  body: JSON.stringify({
    start_date: '2024-01-01',
    end_date: '2024-12-31',
    ou: ['MkrYwuQL000'],
    algorithm: 'Z_SCORE',
    threshold: 2.5
  })
})
```

---

### Issue 2: 401 Unauthorized

**Cause**: Missing or invalid JWT token

**Fix**:
```javascript
// Make sure token is included
const token = localStorage.getItem('auth_token');
headers: {
  'Authorization': `Bearer ${token}`
}
```

---

### Issue 3: 400 Bad Request

**Cause**: Missing required fields in POST body

**Fix**: Check request body matches the required schema:
- `analytics`: Requires `dx`, `pe`, `ou` arrays
- `outlier-detection`: Requires `start_date`, `end_date`, `ou`
- `validation-analysis`: Requires `start_date`, `end_date`, `ou` (string, not array)

---

## 🧪 Testing in Browser Console

```javascript
const token = localStorage.getItem('auth_token');
const connId = '52d9332c-b656-4c64-bc9b-c730ffa7c244';
const baseURL = `/api/v1/portal/connection/dhis2/${connId}`;

// Test POST endpoint (outlier detection)
fetch(`${baseURL}/outlier-detection`, {
  method: 'POST',
  headers: {
    'Authorization': `Bearer ${token}`,
    'Content-Type': 'application/json'
  },
  body: JSON.stringify({
    start_date: '2024-01-01',
    end_date: '2024-12-31',
    ou: ['MkrYwuQL000'],
    algorithm: 'Z_SCORE',
    threshold: 2.5,
    max_results: 10
  })
})
.then(r => r.json())
.then(d => console.log('Outlier detection:', d))
.catch(e => console.error('Error:', e));
```

---

## 📞 Frontend API Client Example

```typescript
// services/dhis2API.ts

export const dhis2API = {
  // Analytics query
  queryAnalytics: async (
    connectionId: string,
    params: {
      dx: string[];  // Indicator/data element UIDs
      pe: string[];  // Period codes
      ou: string[];  // Org unit UIDs
    }
  ) => {
    const response = await fetch(
      `/api/v1/portal/connection/dhis2/${connectionId}/analytics`,
      {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${getToken()}`,
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(params)
      }
    );
    return response.json();
  },

  // Outlier detection
  detectOutliers: async (
    connectionId: string,
    params: {
      start_date: string;
      end_date: string;
      ou: string[];
      algorithm?: 'Z_SCORE' | 'MOD_Z_SCORE' | 'MIN_MAX';
      threshold?: number;
      max_results?: number;
    }
  ) => {
    const response = await fetch(
      `/api/v1/portal/connection/dhis2/${connectionId}/outlier-detection`,
      {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${getToken()}`,
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          algorithm: 'Z_SCORE',
          threshold: 2.5,
          max_results: 500,
          ...params
        })
      }
    );
    return response.json();
  },

  // Validation analysis
  runValidation: async (
    connectionId: string,
    params: {
      start_date: string;
      end_date: string;
      ou: string;  // Single UID, not array!
      vrg?: string[];
    }
  ) => {
    const response = await fetch(
      `/api/v1/portal/connection/dhis2/${connectionId}/validation-analysis`,
      {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${getToken()}`,
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          send_notifications: false,
          persist: false,
          ...params
        })
      }
    );
    return response.json();
  }
};
```

---

## ✅ Summary

**All 7 endpoints are live and working:**

| Endpoint | Method | Status |
|----------|--------|--------|
| indicators | GET | ✅ Working |
| data-elements | GET | ✅ Working |
| org-units | GET | ✅ Working |
| analytics | POST | ✅ Working |
| **outlier-detection** | **POST** | ✅ **Working** |
| validation-rule-groups | GET | ✅ Working |
| validation-analysis | POST | ✅ Working |

**Common mistake**: Using GET for `outlier-detection` - it must be **POST**!

---

**Last Updated**: 2026-06-12  
**Service**: Port 8001 (Admin Chat)  
**Base URL**: `https://api.hiva.chat/api/v1/portal/connection/dhis2/{id}`
