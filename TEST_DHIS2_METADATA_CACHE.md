# DHIS2 Metadata Cache - Test Plan

## Current State (Verified)

✅ Service is running: `localhost:8001` - healthy  
✅ Active connection exists: `52d9332c-b656-4c64-bc9b-c730ffa7c244`  
✅ Test data in cache:
- 3 indicators
- 5 org units

## API Endpoints Status

### 1. Metadata Endpoints (Read)
```bash
# Indicators
GET /api/v1/portal/connection/dhis2/{connection_id}/metadata/indicators

# Org Units  
GET /api/v1/portal/connection/dhis2/{connection_id}/metadata/org-units

# Data Elements
GET /api/v1/portal/connection/dhis2/{connection_id}/metadata/data-elements
```

**Status**: ✅ Implemented and available (require auth)

### 2. Refresh Endpoint (NEW)
```bash
POST /api/v1/portal/connection/dhis2/{connection_id}/refresh-metadata
```

**Status**: ✅ Implemented (requires org_admin role)

## Test Scenarios

### Test 1: Verify Endpoint Returns Data

**Prerequisites**: 
- Valid JWT token or API key for org `4c778994-2d6e-487f-8677-43e6eb702cdc`
- Connection ID: `52d9332c-b656-4c64-bc9b-c730ffa7c244`

**Steps**:
1. Call GET `/api/v1/portal/connection/dhis2/52d9332c-b656-4c64-bc9b-c730ffa7c244/metadata/indicators`
2. Verify response structure:
```json
{
  "items": [
    {
      "id": "TEST001",
      "display_name": "ANC 1st Visit Coverage",
      "program": null
    }
  ],
  "total": 3,
  "page": 1
}
```

**Expected**: ✅ Returns 3 test indicators

### Test 2: Create New Connection (Automatic Cache)

**Prerequisites**:
- Valid DHIS2 instance credentials
- org_admin JWT token

**Steps**:
1. POST `/api/v1/portal/connection/dhis2`
```json
{
  "display_name": "Test Connection",
  "dhis2_url": "https://play.dhis2.org/40",
  "username": "admin",
  "password": "district"
}
```
2. Wait 30-60 seconds for background task
3. Query cache tables:
```sql
SELECT COUNT(*) FROM dhis2_indicator_cache WHERE connection_id = '{new-id}';
SELECT COUNT(*) FROM dhis2_org_unit_cache WHERE connection_id = '{new-id}';
SELECT COUNT(*) FROM dhis2_data_element_cache WHERE connection_id = '{new-id}';
```

**Expected**: 
- ✅ Connection created with status='active'
- ✅ Background task populates cache
- ✅ Cache tables have > 0 rows for the new connection
- ✅ Logs show "Metadata cache populated for conn={id}"

### Test 3: Manual Refresh for Existing Connection

**Prerequisites**:
- Existing connection with empty cache
- org_admin JWT token

**Steps**:
1. POST `/api/v1/portal/connection/dhis2/{connection_id}/refresh-metadata`
2. Check response:
```json
{
  "success": true,
  "message": "Metadata cache refreshed successfully",
  "indicators": 123,
  "data_elements": 456,
  "org_units": 789
}
```
3. Verify cache tables updated

**Expected**: ✅ Cache populated synchronously

### Test 4: Frontend Integration

**Prerequisites**:
- Frontend running
- User logged into portal
- Active DHIS2 connection

**Steps**:
1. Navigate to "Chat with Data" page
2. Select DHIS2 connection from dropdown
3. Check if indicators dropdown populates
4. Check if org units dropdown populates
5. Check if data elements dropdown populates

**Expected**: 
- ✅ Dropdowns show cached metadata
- ✅ No "loading forever" state
- ✅ Can select items and query

## Known Issues & Solutions

### Issue: Frontend shows empty dropdowns

**Diagnosis**:
```bash
# Check if connection has cached data
psql -d hiva_db -c "SELECT COUNT(*) FROM dhis2_indicator_cache WHERE connection_id = '{id}';"
```

**Solutions**:
1. If count=0: Call refresh-metadata endpoint
2. If count>0: Check frontend API calls (network tab)
3. Verify auth token includes correct org_id

### Issue: Background seeding fails

**Diagnosis**:
```bash
# Check logs
tail -100 /tmp/admin_chat.log | grep -i "metadata"
```

**Common causes**:
- DHIS2 instance unreachable
- Invalid credentials
- Network timeout (httpx default: 30s)

**Solution**: 
- Verify connection works: POST `/connection/dhis2/{id}/test`
- Try manual refresh endpoint

### Issue: Stale cache data

**Diagnosis**:
- Cache shows old indicators that no longer exist in DHIS2

**Solution**:
- Call refresh-metadata endpoint
- Cache will be cleared and repopulated

## Monitoring

### Service Logs
```bash
tail -f /tmp/admin_chat.log | grep -E "(metadata|DHIS2|dhis2)"
```

### Database Queries
```sql
-- Cache coverage per connection
SELECT 
    c.id,
    c.display_name,
    c.status,
    COUNT(DISTINCT i.uid) as indicators,
    COUNT(DISTINCT o.uid) as org_units,
    COUNT(DISTINCT d.uid) as data_elements
FROM dhis2_connections c
LEFT JOIN dhis2_indicator_cache i ON i.connection_id = c.id
LEFT JOIN dhis2_org_unit_cache o ON o.connection_id = c.id
LEFT JOIN dhis2_data_element_cache d ON d.connection_id = c.id
WHERE c.status = 'active'
GROUP BY c.id, c.display_name, c.status;
```

### Health Check
```bash
curl -s http://localhost:8001/health | jq '.status'
```

## Rollback Plan

If issues occur:

1. **Stop the service**:
```bash
lsof -ti:8001 | xargs kill -9
```

2. **Revert code changes**:
```bash
cd /opt/hiva/services/ai/admin_chat
git checkout HEAD -- app/api/v1/portal/connections.py
```

3. **Restart service**:
```bash
nohup venv/bin/uvicorn main:app --host 0.0.0.0 --port 8001 > /tmp/admin_chat.log 2>&1 &
```

**Note**: Cache tables will remain (no harm), but new connections won't populate them automatically.

## Success Criteria

✅ New DHIS2 connections automatically populate metadata cache  
✅ Frontend dropdowns display indicators, org units, data elements  
✅ Manual refresh endpoint works for existing connections  
✅ Background seeding is non-blocking (doesn't delay connection creation)  
✅ Service logs show cache population status  
✅ No breaking changes to existing functionality  
