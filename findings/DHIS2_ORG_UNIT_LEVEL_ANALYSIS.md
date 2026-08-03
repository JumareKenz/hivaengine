# DHIS2 Org Unit Level Structure Analysis

**Date:** 2026-06-17  
**Instance:** Gombe State DHIS2  
**Status:** ⚠️ **MISMATCH FOUND**

---

## 📊 Actual DHIS2 Instance Structure

Based on analysis of cached metadata:

| Level | What It Actually Contains | Count | Examples |
|-------|---------------------------|-------|----------|
| **1** | **State** (not National!) | 2 | Gombe State |
| **2** | **LGA** (Local Government Area) | 22 | Akko LGA, Balanga LGA, Billiri LGA |
| **3** | **Ward** | 228 | Akko Ward, Ashaka/Magaba Ward, Awak Ward |
| **4** | **Community** | 1,130 | Abuja J Jibir Community, Akko Community |
| **5** | **Health Facility** | 1,146 | A.T. Shamaki PHCC, Abuja PHC, Akko PHCC |

**Total org units:** 2,528

---

## ⚠️ **Critical Finding: Mismatch with User's Specification**

### **User Said:**
```
Level 1 = National
Level 2 = State
Level 3 = LGA
Level 4 = Ward
Level 5 = Community
Level 6 = Health Facility
```

### **Actual DHIS2 Instance Has:**
```
Level 1 = State         ❌ (User said National)
Level 2 = LGA           ❌ (User said State)
Level 3 = Ward          ❌ (User said LGA)
Level 4 = Community     ❌ (User said Ward)
Level 5 = Health Facility ❌ (User said Community)
Level 6 = (doesn't exist) ❌ (User said Facility)
```

**All levels are shifted down by 1!**

---

## 🎯 Why This Matters

### **Current Backend Code:**
```python
level_patterns = [
    (r'\bhealth\s*facilit(y|ies)\b', lambda m: 6),  # ❌ WRONG - should be 5
    (r'\bfacility\s*level\b', lambda m: 6),         # ❌ WRONG - should be 5
    (r'\bcommunity\s*level\b', lambda m: 5),        # ❌ WRONG - should be 4
    (r'\bward\s*level\b', lambda m: 4),             # ❌ WRONG - should be 3
    (r'\blga\s*level\b', lambda m: 3),              # ❌ WRONG - should be 2
    (r'\bstate\s*level\b', lambda m: 2),            # ❌ WRONG - should be 1
    (r'\bnational\s*level\b', lambda m: 1),         # ❌ DOESN'T EXIST
]
```

### **What Happens When Users Query:**

| User Says | Code Maps To | Actual DHIS2 Level | What User Gets | Correct? |
|-----------|--------------|-------------------|----------------|----------|
| "ward level" | LEVEL-4 | Community | Community data | ❌ WRONG |
| "LGA level" | LEVEL-3 | Ward | Ward data | ❌ WRONG |
| "state level" | LEVEL-2 | LGA | LGA data | ❌ WRONG |
| "facility level" | LEVEL-6 | (doesn't exist) | ERROR | ❌ WRONG |

**Every level query returns the wrong level of data!**

---

## 🔍 Root Cause

This DHIS2 instance is **state-level**, not national-level:
- The top level is "Gombe State" (a single state)
- There is no "Nigeria" or "National" level above it
- The hierarchy starts at state level (Level 1)

**This is common for state-specific DHIS2 deployments** where each state manages its own instance.

---

## ✅ Correct Mapping for This Instance

Based on actual data:

```python
level_patterns = [
    (r'\bhealth\s*facilit(y|ies)\b', lambda m: 5),    # ✅ CORRECT
    (r'\bfacility\s*level\b', lambda m: 5),           # ✅ CORRECT
    (r'\bcommunity\s*level\b', lambda m: 4),          # ✅ CORRECT
    (r'\bward\s*level\b', lambda m: 3),               # ✅ CORRECT
    (r'\blga\s*level\b', lambda m: 2),                # ✅ CORRECT
    (r'\bstate\s*level\b', lambda m: 1),              # ✅ CORRECT
    # "national level" should not be supported for this instance
]
```

---

## 📊 Expected Query Behavior After Fix

| User Query | Should Map To | Returns Data For |
|------------|---------------|------------------|
| "data at state level" | LEVEL-1 | Gombe State (top level) |
| "data at LGA level" | LEVEL-2 | All 22 LGAs in Gombe |
| "data at ward level" | LEVEL-3 | All 228 wards |
| "data at community level" | LEVEL-4 | All 1,130 communities |
| "data at facility level" | LEVEL-5 | All 1,146 health facilities |
| "data at national level" | ❌ ERROR | Should tell user "no national level in this instance" |

---

## 🎯 Recommended Fix

### **Option 1: Fix for This Instance (Quick)**

Update `dhis2_nl_query.py` lines 354-367:

```python
level_patterns = [
    (r'\blevel\s*(\d)\b', lambda m: int(m.group(1))),
    (r'\bhealth\s*facilit(y|ies)\b', lambda m: 5),    # Changed from 6
    (r'\bfacility\s*level\b', lambda m: 5),           # Changed from 6
    (r'\bcommunity\s*level\b', lambda m: 4),          # Changed from 5
    (r'\bward\s*level\b', lambda m: 3),               # Changed from 4
    (r'\blga\s*level\b', lambda m: 2),                # Changed from 3
    (r'\bstate\s*level\b', lambda m: 1),              # Changed from 2
    # Removed national level - doesn't exist in Gombe instance
]
```

**Pros:** Fixes queries immediately  
**Cons:** Won't work if you add a national-level DHIS2 instance later

---

### **Option 2: Dynamic Level Detection (Robust)**

Query the DHIS2 instance to understand its hierarchy:

```python
async def _detect_org_unit_hierarchy(connection_id: str) -> Dict[int, str]:
    """
    Detect what each level represents in this DHIS2 instance
    by analyzing cached org unit names.
    """
    cache = get_dhis2_metadata_cache()
    
    # Get samples from each level
    levels = {}
    for level in range(1, 7):
        samples = await cache.get_org_units_at_level(connection_id, level, limit=10)
        if not samples:
            break
            
        # Detect type based on names
        names_lower = [s['display_name'].lower() for s in samples]
        
        if any('state' in n for n in names_lower):
            levels[level] = 'state'
        elif any('local government' in n for n in names_lower):
            levels[level] = 'lga'
        elif any('ward' in n for n in names_lower):
            levels[level] = 'ward'
        elif any('community' in n for n in names_lower):
            levels[level] = 'community'
        elif any('phc' in n or 'health' in n for n in names_lower):
            levels[level] = 'facility'
    
    return levels
```

Then map user queries to detected levels.

**Pros:** Works with any DHIS2 instance hierarchy  
**Cons:** More complex, requires metadata cache to be populated

---

### **Option 3: Configuration Per Connection (Most Flexible)**

Add a `level_mapping` JSON field to `dhis2_connections` table:

```sql
ALTER TABLE dhis2_connections 
ADD COLUMN level_mapping JSONB DEFAULT '{
  "state": 1,
  "lga": 2,
  "ward": 3,
  "community": 4,
  "facility": 5
}'::jsonb;
```

Then use this mapping when parsing queries.

**Pros:** Supports multiple instances with different hierarchies  
**Cons:** Requires database migration

---

## 🚨 Impact on Current Queries

### **Queries that are BROKEN right now:**

1. **"deliveries at LGA level"**
   - Maps to: LEVEL-3
   - Actually queries: Ward level ❌
   - Should query: LGA level (LEVEL-2)

2. **"ANC coverage at ward level"**
   - Maps to: LEVEL-4
   - Actually queries: Community level ❌
   - Should query: Ward level (LEVEL-3)

3. **"facilities with stock data"**
   - Maps to: LEVEL-6
   - Result: ERROR (level 6 doesn't exist) ❌
   - Should query: Facility level (LEVEL-5)

### **User's Earlier Query:**
```
"Is there any pattern for deliveries at the LGA level for the last 12 months?"
```

**What happened:**
- Backend parsed: `org_unit_level = 3`
- Sent to DHIS2: `ou=LEVEL-3`
- DHIS2 returned: Ward-level data ❌
- User saw: "across the wards" (incorrect level)

**This explains the user's complaint!**

---

## ✅ Recommended Action

**Immediate:** Apply Option 1 (quick fix for Gombe instance)

**Long-term:** Consider Option 3 (configuration per connection) if you'll connect to:
- National-level DHIS2 instances
- Other state-level instances with different hierarchies
- International DHIS2 instances

---

## 📝 Testing After Fix

Test queries that should work:

```
✅ "show deliveries at LGA level" → LEVEL-2 (22 LGAs)
✅ "show ANC at ward level" → LEVEL-3 (228 wards)
✅ "show data at facility level" → LEVEL-5 (1,146 facilities)
✅ "show coverage at state level" → LEVEL-1 (Gombe State)
```

Test query that should fail gracefully:

```
❌ "show data at national level" → Error: "This instance has no national level"
```

---

## 🎯 Summary

**Current State:** ❌ All level queries return wrong level of data

**Root Cause:** Backend assumes 6-level hierarchy starting with national, but instance only has 5 levels starting with state

**Fix Required:** Yes - adjust level mapping from (1-6) to (1-5) with correct semantic mapping

**Impact:** High - affects all queries that mention levels (LGA, ward, facility, etc.)
