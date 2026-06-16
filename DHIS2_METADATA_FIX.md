# DHIS2 Metadata Cache Issue - Root Cause and Fix

## Problem Description

The DHIS2 connector "Chat with Data" feature in the admin chat service (port 8001) was not displaying indicators, data elements, or organization units in the frontend dropdowns, even though:
- The backend API endpoints existed
- The database tables were created
- Connections were active

## Root Cause

When a DHIS2 connection was created via `POST /api/v1/portal/connection/dhis2`, the system was only populating the **Schema Sage** metadata tables (`sage_semantic_mappings`) for NL→SQL queries, but **NOT** populating the **UI metadata cache tables** that the frontend dropdowns rely on:

- `dhis2_indicator_cache`
- `dhis2_data_element_cache`
- `dhis2_org_unit_cache`

### Why This Happened

The `_seed_metadata_bg()` function in `connections.py` only called:
```python
from app.services.dhis2_metadata import seed_dhis2_metadata
```

This function populates Schema Sage glossary entries for NL queries, but does NOT populate the cache tables.

The cache population function `fetch_and_cache_metadata()` from `Dhis2MetadataCache` existed but was only called manually from the report builder endpoint, never automatically on connection creation.

## The Fix

### 1. Modified `_seed_metadata_bg()` Function

**File**: `/opt/hiva/services/ai/admin_chat/app/api/v1/portal/connections.py`

Updated the background metadata seeding to populate BOTH:
1. Schema Sage glossary (for NL queries)
2. UI metadata cache (for dropdowns)

```python
async def _seed_metadata_bg(
    conn_id: str, org_id: str, dhis2_url: str, username: str, password: str
) -> None:
    """
    Seed both Schema Sage glossary entries AND the UI metadata cache.
    The glossary enables NL→SQL queries; the cache populates dropdowns.
    """
    try:
        from app.services.dhis2_metadata import seed_dhis2_metadata
        from app.services.dhis2_metadata_cache import get_dhis2_metadata_cache

        pool = get_platform_db()

        # 1. Seed Schema Sage glossary for NL→SQL
        await seed_dhis2_metadata(
            connection_id=conn_id,
            org_id=org_id,
            dhis2_api_url=dhis2_url,
            username=username,
            password=password,
            platform_pool=pool,
        )

        # 2. Populate UI metadata cache for dropdowns
        cache = get_dhis2_metadata_cache()
        result = await cache.fetch_and_cache_metadata(
            dhis2_url=dhis2_url,
            username=username,
            password=password,
            connection_id=conn_id,
        )

        if result.get("success"):
            logger.info(
                "Metadata cache populated for conn=%s: %d indicators, %d data elements, %d org units",
                conn_id, result.get("indicators", 0), result.get("data_elements", 0), result.get("org_units", 0)
            )
        else:
            logger.warning(
                "Metadata cache population failed for conn=%s: %s",
                conn_id, result.get("errors", ["Unknown error"])
            )

    except Exception as exc:
        logger.warning("Background DHIS2 metadata seed failed conn=%s: %s", conn_id, exc)
```

### 2. Added Manual Refresh Endpoint

Added a new endpoint to manually trigger metadata cache refresh for existing connections:

```python
@router.post(
    "/connection/dhis2/{conn_id}/refresh-metadata",
    status_code=status.HTTP_200_OK,
    summary="Refresh metadata cache for a DHIS2 connection",
)
async def refresh_dhis2_metadata(
    conn_id: str,
    user: OrgUser = Depends(require_org_admin),
    _: None = Depends(_require_platform_db),
) -> Dict[str, Any]:
    """
    Manually trigger metadata cache refresh for an existing connection.
    Useful when DHIS2 instance has new indicators/org units, or if the
    initial cache population failed.
    """
    # ... implementation ...
```

## Testing the Fix

### Verify Metadata Endpoints Exist

```bash
# Check indicators endpoint (requires auth)
curl "http://localhost:8001/api/v1/portal/connection/dhis2/{connection-id}/metadata/indicators?page=1&page_size=10"

# Check org units endpoint (requires auth)
curl "http://localhost:8001/api/v1/portal/connection/dhis2/{connection-id}/metadata/org-units?page=1&page_size=10"
```

### Check Cache Tables

```sql
-- Check indicator cache
SELECT connection_id, COUNT(*) as indicator_count 
FROM dhis2_indicator_cache 
GROUP BY connection_id;

-- Check org unit cache
SELECT connection_id, COUNT(*) as orgunit_count 
FROM dhis2_org_unit_cache 
GROUP BY connection_id;

-- Check data element cache
SELECT connection_id, COUNT(*) as de_count 
FROM dhis2_data_element_cache 
GROUP BY connection_id;
```

### Test with Sample Data

For testing, sample data was inserted:

```sql
-- Insert test indicators
INSERT INTO dhis2_indicator_cache 
    (connection_id, uid, code, display_name, short_name, description, numerator, denominator, annualized, cached_at)
VALUES 
    ('52d9332c-b656-4c64-bc9b-c730ffa7c244', 'TEST001', 'ANC1', 'ANC 1st Visit Coverage', 'ANC1 Coverage', 'Antenatal Care 1st Visit', '#{DE001}', '#{DE002}', false, NOW()),
    ('52d9332c-b656-4c64-bc9b-c730ffa7c244', 'TEST002', 'IMM', 'Immunization Coverage', 'IMM Coverage', 'Immunization rate', '#{DE003}', '#{DE004}', false, NOW()),
    ('52d9332c-b656-4c64-bc9b-c730ffa7c244', 'TEST003', 'MAL', 'Malaria Incidence', 'Malaria Inc', 'Malaria cases per 1000', '#{DE005}', '#{DE006}', true, NOW());

-- Insert test org units
INSERT INTO dhis2_org_unit_cache 
    (connection_id, uid, code, display_name, short_name, level, parent_uid, cached_at)
VALUES 
    ('52d9332c-b656-4c64-bc9b-c730ffa7c244', 'OU001', 'NAT', 'National', 'National', 1, NULL, NOW()),
    ('52d9332c-b656-4c64-bc9b-c730ffa7c244', 'OU002', 'REG1', 'Region 1', 'R1', 2, 'OU001', NOW()),
    ('52d9332c-b656-4c64-bc9b-c730ffa7c244', 'OU003', 'REG2', 'Region 2', 'R2', 2, 'OU001', NOW());
```

## For Existing Connections

For connections created before this fix, you have two options:

### Option 1: Use the Refresh Endpoint (once it's exposed to frontend)
```bash
POST /api/v1/portal/connection/dhis2/{connection-id}/refresh-metadata
```

### Option 2: Recreate the Connection
1. Delete the old connection (soft-delete, status → 'revoked')
2. Create a new connection with the same credentials
3. The metadata cache will populate automatically in the background

## Impact

- **New connections**: Will automatically have metadata cached ✓
- **Existing connections**: Need manual refresh or recreation
- **Performance**: Background seeding is non-blocking
- **User experience**: Dropdowns will populate correctly after cache is seeded

## Related Files

- `/opt/hiva/services/ai/admin_chat/app/api/v1/portal/connections.py` - Connection management & cache seeding
- `/opt/hiva/services/ai/admin_chat/app/api/v1/portal/dhis2.py` - DHIS2 metadata endpoints
- `/opt/hiva/services/ai/admin_chat/app/services/dhis2_metadata_cache.py` - Cache population service
- `/opt/hiva/services/ai/admin_chat/app/services/dhis2_metadata.py` - Schema Sage glossary seeding

## Deployment Notes

1. **No migration required** - Database tables already exist
2. **Service restart required** - Code changes need to be loaded
3. **Existing connections** - Will continue to work but won't have cached metadata until refreshed
4. **New connections** - Will automatically populate cache in background

## Restart Command

```bash
cd /opt/hiva/services/ai/admin_chat
lsof -ti:8001 | xargs kill -9
nohup venv/bin/uvicorn main:app --host 0.0.0.0 --port 8001 > /tmp/admin_chat.log 2>&1 &
```
