# 🔥 DHIS2 Dropdowns - Quick Fix Guide

## The Problem
- ❌ Org Units dropdown: Empty
- ❌ Data Elements dropdown: Missing or empty
- ⚠️ Indicators dropdown: May work

## The Solution (3 Steps)

### Step 1: Add Missing Endpoint

The **data elements endpoint** was missing. It's now available:

```typescript
// Add this to your DHIS2 API client:
getDataElements: async (connectionId: string, params?: MetadataParams) => {
  const qs = new URLSearchParams({
    page: String(params?.page || 1),
    page_size: String(params?.pageSize || 50),
    ...(params?.search && { search: params.search })
  });
  
  const response = await fetch(
    `/api/v1/portal/connection/dhis2/${connectionId}/metadata/data-elements?${qs}`,
    { headers: { Authorization: `Bearer ${getToken()}` } }
  );
  
  return response.json();
}
```

### Step 2: Verify API URLs

Make sure your API client uses these **exact URLs**:

```typescript
✅ `/api/v1/portal/connection/dhis2/${id}/metadata/indicators`
✅ `/api/v1/portal/connection/dhis2/${id}/metadata/org-units`      // Note: hyphen!
✅ `/api/v1/portal/connection/dhis2/${id}/metadata/data-elements`  // Note: hyphen!
```

### Step 3: Check Response Handling

All endpoints return the **same format**:

```json
{
  "items": [
    { "id": "...", "display_name": "..." }
  ],
  "total": 187,
  "page": 1
}
```

Make sure you access `.items`:

```typescript
const response = await dhis2API.getDataElements(connectionId);
setDataElements(response.items); // ✅ Use .items
// NOT: setDataElements(response) ❌
```

---

## Test It

Run this in browser console after selecting the connection:

```javascript
const token = localStorage.getItem('auth_token'); // adjust if needed
const connId = '52d9332c-b656-4c64-bc9b-c730ffa7c244';

// Test all three endpoints
['indicators', 'org-units', 'data-elements'].forEach(type => {
  fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/${type}?page=1&page_size=5`, {
    headers: { 'Authorization': `Bearer ${token}` }
  })
  .then(r => r.json())
  .then(d => console.log(`✅ ${type}:`, d.total, 'items'));
});
```

**Expected output:**
```
✅ indicators: 8 items
✅ org-units: 1264 items
✅ data-elements: 187 items
```

---

## Common Issues

### Issue: 401 Unauthorized
**Fix**: Check JWT token is being sent in Authorization header

### Issue: 404 Not Found
**Fix**: Check URL spelling (especially `org-units` and `data-elements` with hyphens)

### Issue: Items undefined
**Fix**: Access `response.items` not just `response`

### Issue: Empty array despite 200 OK
**Fix**: Wrong connection ID - use `52d9332c-b656-4c64-bc9b-c730ffa7c244`

---

## What You Should See

After selecting the `indicatorStats` connection:

| Dropdown | Count | Sample Items |
|----------|-------|--------------|
| **Indicators** | 8 | "Percentage of deliveries by skilled attendant" |
| **Data Elements** | 187 | "ANC Hepatitis B test done", "BCG doses given" |
| **Org Units** | 1,264 | "Gombe State", "Akko LGA", "Akko Ward" |

---

## Need More Help?

See full guide: `/opt/hiva/FRONTEND_DHIS2_INTEGRATION_GUIDE.md`

Or run these debug commands:
```bash
# Backend status
curl -s http://localhost:8001/health | jq

# Cache data
psql -d hiva_db -c "
  SELECT 'Indicators' as type, COUNT(*) 
  FROM dhis2_indicator_cache 
  WHERE connection_id = '52d9332c-b656-4c64-bc9b-c730ffa7c244'
  UNION ALL
  SELECT 'Data Elements', COUNT(*) 
  FROM dhis2_data_element_cache 
  WHERE connection_id = '52d9332c-b656-4c64-bc9b-c730ffa7c244'
  UNION ALL
  SELECT 'Org Units', COUNT(*) 
  FROM dhis2_org_unit_cache 
  WHERE connection_id = '52d9332c-b656-4c64-bc9b-c730ffa7c244';
"
```
