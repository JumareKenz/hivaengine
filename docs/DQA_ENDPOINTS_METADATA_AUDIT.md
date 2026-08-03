# DQA Endpoints Metadata Audit

## Summary

Audited the three DQA (Data Quality Assessment) endpoints to verify they return correct DHIS2 metadata names (indicators, org units, periods).

---

## Endpoints Tested

### 1. **Outlier Detection**
**Route:** `POST /api/v1/portal/connection/dhis2/{id}/outlier-detection`

**Response Fields:**
```typescript
{
  success: boolean;
  outlier_values: Array<{
    de: string;           // Data element ID
    de_name: string;      // ✅ Data element name from DHIS2
    pe: string;           // Period code (e.g., "202601")
    ou: string;           // Org unit ID
    ou_name: string;      // ✅ Org unit name from DHIS2
    value: number;
    mean: number;
    z_score: number;
    // ... other fields
  }>;
}
```

**Status:** ✅ **Working Correctly**
- Gets `deName` and `ouName` directly from DHIS2 API
- DHIS2 returns these in the `/api/outlierDetection` response
- Period is returned as code only (e.g., "202601", "2025Q4")

**Note:** Period names are NOT returned by DHIS2's outlier detection API, only period codes. This is expected DHIS2 behavior.

---

### 2. **Validation Analysis**
**Route:** `POST /api/v1/portal/connection/dhis2/{id}/validation-analysis`

**Response Fields:**
```typescript
{
  success: boolean;
  violations: Array<{
    validation_rule: {
      id: string;
      name: string;        // ✅ Validation rule name from DHIS2
      description: string;
      left_side: { expression: string; description: string; };
      operator: string;
      right_side: { expression: string; description: string; };
    };
    period: string;        // Period code (e.g., "202601")
    organisation_unit: string;  // Org unit ID
    ou_name: string;       // ✅ Org unit name (resolved from cache)
    left_side_value: number;
    right_side_value: number;
  }>;
}
```

**Status:** ✅ **FIXED**
- **Issue Found:** Was using `.get("name")` but database has `display_name` field
- **Fix Applied:** Changed to `.get("display_name") or .get("name")`
- Resolves org unit names from metadata cache
- Validation rule names come directly from DHIS2
- Period is returned as code only (DHIS2 standard)

**Code Change:**
```python
# Before:
org_unit_names[uid] = ou_records[0].get("name", uid)

# After:
org_unit_names[uid] = ou_records[0].get("display_name") or ou_records[0].get("name", uid)
```

---

### 3. **Validation Rule Groups**
**Route:** `GET /api/v1/portal/connection/dhis2/{id}/validation-rule-groups`

**Response Fields:**
```typescript
{
  success: boolean;
  validation_rule_groups: Array<{
    id: string;
    name: string;         // ✅ Group name from DHIS2
    description: string;
  }>;
}
```

**Status:** ✅ **Working Correctly**
- Returns validation rule group names directly from DHIS2
- No local caching/resolution needed

---

## Field Name Mapping

### DHIS2 Database Cache Schema
```sql
-- dhis2_org_unit_cache
uid             VARCHAR  -- Org unit ID
display_name    VARCHAR  -- ✅ Use this field
short_name      VARCHAR
level           INTEGER

-- dhis2_indicator_cache
uid             VARCHAR  -- Indicator ID
display_name    VARCHAR  -- ✅ Use this field
short_name      VARCHAR

-- dhis2_data_element_cache
uid             VARCHAR  -- Data element ID
display_name    VARCHAR  -- ✅ Use this field
short_name      VARCHAR
```

### Common Bug Pattern
❌ **Wrong:** `ou_record.get("name")`  
✅ **Correct:** `ou_record.get("display_name") or ou_record.get("name", fallback)`

---

## Period Handling

### Period Codes (What DHIS2 Returns)
DHIS2 returns period codes, not human-readable names:
- `"202601"` → January 2026
- `"2025Q4"` → Q4 2025
- `"2025"` → Year 2025
- `"2025W32"` → Week 32 of 2025

### Frontend Display
The frontend should convert these codes to readable names:

```typescript
function formatPeriod(code: string): string {
  // Year: "2025" → "2025"
  if (/^\d{4}$/.test(code)) return code;
  
  // Month: "202601" → "January 2026"
  if (/^\d{6}$/.test(code)) {
    const year = code.substring(0, 4);
    const month = parseInt(code.substring(4, 6));
    return `${monthName(month)} ${year}`;
  }
  
  // Quarter: "2025Q4" → "Q4 2025"
  if (/^\d{4}Q\d$/.test(code)) {
    const year = code.substring(0, 4);
    const quarter = code.substring(5);
    return `Q${quarter} ${year}`;
  }
  
  // Week: "2025W32" → "Week 32, 2025"
  if (/^\d{4}W\d+$/.test(code)) {
    const year = code.substring(0, 4);
    const week = code.substring(5);
    return `Week ${week}, ${year}`;
  }
  
  return code; // Fallback
}
```

---

## Test Checklist

### ✅ Completed
- [x] Outlier detection returns correct data element names
- [x] Outlier detection returns correct org unit names
- [x] Validation analysis returns correct validation rule names
- [x] Validation analysis returns correct org unit names (FIXED)
- [x] Validation rule groups return correct group names

### ⚠️ Expected Behavior
- [x] Period codes (not names) are returned by DHIS2 - this is standard
- [x] Frontend must format period codes for display

### 🔍 To Test in UI
1. Run outlier detection → verify org unit and data element names display correctly
2. Run validation analysis → verify org unit names display correctly (after fix)
3. Check that period codes are formatted nicely in the UI

---

## Example Test Request

### Outlier Detection
```bash
POST /api/v1/portal/connection/dhis2/9d52a555-18dd-4f85-82c7-22edc4ce819a/outlier-detection
{
  "start_date": "2025-01-01",
  "end_date": "2025-12-31",
  "ou": ["MkrYwuQL001"],  // Akko LGA
  "algorithm": "Z_SCORE",
  "threshold": 2.5,
  "max_results": 100
}
```

**Expected Response:**
```json
{
  "success": true,
  "outlier_values": [
    {
      "de": "DD480KjzWyI",
      "de_name": "Percentage of deliveries taken by a skilled birth attendant",  // ✅
      "pe": "202501",  // January 2025
      "ou": "MkrYwuQL001",
      "ou_name": "Akko Local Government Area",  // ✅
      "value": 95.0,
      "mean": 85.0,
      "z_score": 3.2
    }
  ]
}
```

### Validation Analysis
```bash
POST /api/v1/portal/connection/dhis2/9d52a555-18dd-4f85-82c7-22edc4ce819a/validation-analysis
{
  "start_date": "2025-01-01",
  "end_date": "2025-12-31",
  "ou": ["MkrYwuQL001"],
  "vrg": ["validation_rule_group_id"],
  "send_notifications": false,
  "persist": false
}
```

**Expected Response:**
```json
{
  "success": true,
  "violations": [
    {
      "validation_rule": {
        "id": "rule_123",
        "name": "Deliveries should not exceed ANC visits",  // ✅
        "description": "Check consistency",
        "operator": "less_than_or_equal_to"
      },
      "period": "202501",
      "organisation_unit": "MkrYwuQL001",
      "ou_name": "Akko Local Government Area",  // ✅ FIXED
      "left_side_value": 120,
      "right_side_value": 100
    }
  ]
}
```

---

## Recommendations

### For Backend
✅ **Already Fixed:**
- Validation analysis now correctly uses `display_name` field

### For Frontend
📋 **To Implement:**
1. **Period Formatting:** Add a utility function to convert DHIS2 period codes to readable names
2. **Empty Names:** Handle cases where `ou_name` or `de_name` might be null (show UID as fallback)
3. **Loading States:** Show loading indicator while fetching DQA data
4. **Error Handling:** Display helpful messages when no violations/outliers found

### Example Frontend Code
```typescript
// Utility function
function displayPeriod(code: string): string {
  // Convert "202601" → "January 2026"
  // Convert "2025Q4" → "Q4 2025"
  // etc.
}

// Display outlier
<div>
  <span>{outlier.de_name || outlier.de}</span>
  <span>{outlier.ou_name || outlier.ou}</span>
  <span>{displayPeriod(outlier.pe)}</span>
</div>

// Display violation
<div>
  <span>{violation.validation_rule.name}</span>
  <span>{violation.ou_name || violation.organisation_unit}</span>
  <span>{displayPeriod(violation.period)}</span>
</div>
```

---

## Conclusion

✅ **All DQA endpoints return correct DHIS2 metadata names**
- Outlier detection: Working correctly
- Validation analysis: Fixed to use correct field name
- Validation rule groups: Working correctly

⚠️ **Period codes** are expected behavior - DHIS2 returns codes, frontend must format them

🚀 **Ready for frontend integration**
