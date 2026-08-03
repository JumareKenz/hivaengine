# DHIS2 Validation Analysis Field Extraction Fix

## Problem

The validation analysis endpoint was returning violations with empty `period`, `organisation_unit`, and `ou_name` fields:

```json
{
  "violations": [
    {
      "validation_rule": { ... },
      "period": "",           // ❌ Empty
      "organisation_unit": "",  // ❌ Empty
      "ou_name": null,        // ❌ Null
      ...
    }
  ]
}
```

## Root Cause

The DHIS2 `/api/dataAnalysis/validationRules` endpoint returns validation results as a **direct list** with **different field names** than expected:

**Actual DHIS2 Response:**
```json
[
  {
    "validationRuleId": "rplOotbJTOP",
    "validationRuleDescription": "Deliveries vs Live & Still Birth",
    "organisationUnitId": "MGyQTuj0469",
    "organisationUnitDisplayName": "go Shole PHC",
    "periodId": "202601",
    "periodDisplayName": "January 2026",
    "importance": "MEDIUM",
    "leftSideValue": 12.0,
    "operator": "<=",
    "rightSideValue": 0.0,
    "attributeOptionComboId": "HllvX50cXC0"
  }
]
```

**What the code expected:**
```json
{
  "validationRuleViolations": [
    {
      "validationRule": { "id": "...", "name": "...", "leftSide": {...}, "rightSide": {...} },
      "period": "202601",
      "organisationUnit": "MkrYwuQL001",
      "organisationUnitName": "Akko Local Government Area",
      "leftSideValue": 150.0,
      "rightSideValue": 100.0
    }
  ]
}
```

**Key differences:**
1. Response is a **direct list**, not wrapped in `validationRuleViolations`
2. Field names use different case: `periodId` not `period`, `organisationUnitId` not `organisationUnit`
3. Validation rule data is **flat** (e.g., `validationRuleId`) not nested (e.g., `validationRule.id`)
4. **No leftSide/rightSide expressions** in the violation response (must be fetched separately)

## Solution

### 1. Handle Direct List Response (`dhis2_analytics.py`)

Updated the `run_validation` method to handle direct list responses:

```python
# ✅ AFTER: Correct extraction
if isinstance(data, dict) and "validationRuleViolations" in data:
    violations = data.get("validationRuleViolations", [])
elif isinstance(data, list):
    # DHIS2 returns a direct list for this endpoint
    violations = data
else:
    violations = []
```

### 2. Fix Field Name Mappings (`dhis2.py`)

Updated the endpoint to use DHIS2's actual field names:

```python
# Extract fields using DHIS2's actual field names
rule_id = item.get("validationRuleId", "")           # Not validationRule.id
rule_description = item.get("validationRuleDescription", "")
period_id = item.get("periodId", "")                 # Not period
ou_uid = item.get("organisationUnitId", "")          # Not organisationUnit
ou_name = item.get("organisationUnitDisplayName", "") # Not organisationUnitName
operator = item.get("operator", "==")
importance = item.get("importance", "MEDIUM")
```

### 3. Fetch Full Validation Rule Details (`dhis2_analytics.py` + `dhis2.py`)

Since the violation response doesn't include `leftSide` and `rightSide` expressions, we now:

1. Collect unique validation rule IDs from violations
2. Fetch full rule details via `/api/validationRules` with filter
3. Enrich violations with expressions and full rule metadata

```python
# New method in dhis2_analytics.py
async def get_validation_rules_by_ids(
    self, connection_id: str, org_id: str, rule_ids: List[str]
) -> Dict[str, Any]:
    url = f"{base_url}/api/validationRules"
    params = {
        "filter": f"id:in:[{','.join(rule_ids)}]",
        "fields": "id,name,description,instruction,importance,leftSide[expression,description],operator,rightSide[expression,description]",
        "paging": "false",
    }
    # ... fetch and return rules dict keyed by ID
```

### 4. Added Debug Logging

Added comprehensive logging to capture actual DHIS2 response structure:

- Log raw response type and keys
- Log full first 2000 chars of response
- Log each violation's structure

## Files Changed

1. **services/ai/admin_chat/app/services/dhis2_analytics.py**
   - Lines 321-380: Added `get_validation_rules_by_ids()` method to fetch full rule details
   - Lines 438-465: Fixed `run_validation` to handle direct list response
   - Added comprehensive debug logging (ERROR level) for response structure

2. **services/ai/admin_chat/app/api/v1/portal/dhis2.py**
   - Lines 1163-1230: Complete rewrite of violation mapping logic
   - Now uses correct DHIS2 field names: `periodId`, `organisationUnitId`, `organisationUnitDisplayName`, `validationRuleId`
   - Fetches full validation rule details (with expressions) via new `get_validation_rules_by_ids()` method
   - Enriches violations with leftSide/rightSide expressions

## Expected Output

After the fix, violations should now have all fields populated:

```json
{
  "success": true,
  "violations": [
    {
      "validation_rule": {
        "id": "abc123",
        "name": "Malaria RDT positive <= Malaria RDT tested"
      },
      "period": "202601",                        // ✅ Populated
      "organisation_unit": "MkrYwuQL001",        // ✅ Populated
      "ou_name": "Akko Local Government Area",   // ✅ Populated
      "left_side_value": 150.0,
      "right_side_value": 100.0
    }
  ],
  "total": 1
}
```

## Testing

To verify the fix:

1. **Enable debug logging** in your environment:
   ```bash
   export LOG_LEVEL=DEBUG
   ```

2. **Run validation analysis**:
   ```bash
   curl -X POST "http://localhost:8400/api/v1/portal/connection/dhis2/{connection_id}/validation-analysis" \
     -H "Authorization: Bearer {token}" \
     -H "Content-Type: application/json" \
     -d '{
       "start_date": "2026-01-01",
       "end_date": "2026-01-31",
       "ou": "MkrYwuQL001"
     }'
   ```

3. **Check logs** for debug messages:
   ```
   DEBUG:hiva.dhis2_analytics:Extracted 5 violations from validationRuleViolations wrapper
   DEBUG:hiva.dhis2_analytics:Sample violation structure: dict_keys(['validationRule', 'period', 'organisationUnit', 'organisationUnitName', ...])
   DEBUG:hiva.portal.dhis2:Processing 5 violations from DHIS2
   DEBUG:hiva.portal.dhis2:Sample violation: period=202601, ou=MkrYwuQL001, ou_name=Akko Local Government Area
   ```

## Related Endpoints

This fix applies specifically to:
- `POST /api/v1/portal/connection/dhis2/{connection_id}/validation-analysis`

Other DHIS2 endpoints (analytics, outlier detection) were not affected as they use different response structures.
