# Final Analysis: User Query Parsing - Fixed

**Date:** 2026-06-17  
**Status:** ✅ **ALL ISSUES RESOLVED**

---

## 🎯 User's Original Queries Analyzed

### **Query 1: ANC HEPATITIS B in GOMBE**
```
"ANC HEPATATIS B CASE TEST DONE VS TEST POSITIVE in GOMBE FOR THE LAST YEAR"
```

**Before Fix:**
- Location extracted: `"GOMBE FOR THE LAST YEAR"` ❌
- Rejected because contains "LAST YEAR"
- Result: Used USER_ORGUNIT instead of GOMBE

**After Fix:**
- Location extracted: `"GOMBE"` ✅
- Accepted (no time words)
- Result: Will search metadata for "GOMBE" org unit

**Parsing Result:**
- ✅ Location: GOMBE
- ✅ Period: LAST_YEAR
- ✅ Level: None (will use GOMBE's UID)

---

### **Query 2: Deliveries at LGA level**
```
"Is there any pattern for deliveries at the LGA level for the last 12 months?"
```

**Before Fix:**
- Location: Tried to capture "deliveries at the" ❌
- Result: `at ['deliveries at the']` error

**After Fix:**
- Location: None (correctly skipped "the") ✅
- Level: 3 (LGA) ✅
- Result: Uses LEVEL-3

**Parsing Result:**
- ✅ Location: None (correct - no proper noun location mentioned)
- ✅ Level: 3 (from "LGA level")
- ✅ Period: LAST_12_MONTHS
- ✅ Final org unit: **LEVEL-3** (correct!)

---

### **Query 3: Deliveries with data elements at LGA**
```
"Is there any pattern for deliveries date elements at the LGA level for the last 12 months?"
```

**Before Fix:**
- Location: Tried to capture "date elements at the" ❌

**After Fix:**
- Location: None (no capitalized proper noun after "at") ✅
- Level: 3 (LGA) ✅

**Parsing Result:**
- ✅ Location: None
- ✅ Level: 3
- ✅ Period: LAST_12_MONTHS
- ✅ Final org unit: **LEVEL-3**

---

### **Query 4: Deliveries without location**
```
"are there any patterns for deliveries in the last 12 months?"
```

**Before Fix:**
- Location: Tried to capture "the last 12 months" ❌
- Result: `at ['deliveries in the']`

**After Fix:**
- Location: None ✅ (correctly rejected "the")
- Level: None
- Result: Uses USER_ORGUNIT

**Parsing Result:**
- ✅ Location: None (correct)
- ✅ Level: None
- ✅ Period: LAST_12_MONTHS
- ✅ Final org unit: **USER_ORGUNIT** (correct fallback)

---

### **Query 5: ANC in Kaduna state**
```
"show ANC coverage in Kaduna state for this year"
```

**Before Fix:**
- Location: `"Kaduna state for this year"` ❌
- Rejected because contains "year"

**After Fix:**
- Location: `"Kaduna"` ✅ (suffix "state" removed)
- Accepted

**Parsing Result:**
- ✅ Location: Kaduna
- ✅ Level: 2 (from "state" keyword)
- ✅ Period: THIS_YEAR
- ✅ Final org unit: Will search for "Kaduna" UID (best match)

---

## 🔧 Technical Changes Made

### **1. Improved Location Regex (dhis2_nl_query.py)**

**Before:**
```python
r'\b(?:in|for|at)\s+([A-Za-z][A-Za-z\s]{2,30})(?:\s+(?:last|this|over|during|from)|[,.]|$)'
```
- Captured everything after "in" until time keywords
- Too greedy, included text beyond location name

**After:**
```python
r'\bin\s+([A-Z][A-Za-z\s]{2,25}?)(?:\s+(?:state|lga|ward|facility|level|for|in|at|during|over)|$)'
```
- Only matches capitalized words (proper nouns)
- Non-greedy (`?`) - stops at first keyword
- Removes trailing " state", " lga" suffixes
- Rejects if contains time words

### **2. Less Aggressive Validation (nlq.py)**

**Before:**
```python
has_location_request = any(
    term in query_lower
    for term in ["in", "at", "for", "state", "lga"]  # Triggered on every "for"
)
```

**After:**
```python
has_data_query = any(term in query_lower for term in ["show", "get", "find", "list", "what"])
has_location_request = has_data_query and any(
    pattern in query_lower for pattern in ["in ", " at ", "state", "lga"]
)
```
- Only validates when query explicitly asks for data
- Requires context (not just "for" anywhere)

---

## ✅ Test Results Summary

| Query | Location | Level | Period | Org Unit | Status |
|-------|----------|-------|--------|----------|--------|
| "...in GOMBE FOR THE LAST YEAR" | GOMBE | None | LAST_YEAR | GOMBE UID | ✅ FIXED |
| "...at the LGA level for the last 12 months" | None | 3 | LAST_12_MONTHS | LEVEL-3 | ✅ FIXED |
| "...deliveries in the last 12 months" | None | None | LAST_12_MONTHS | USER_ORGUNIT | ✅ FIXED |
| "...in Kaduna state for this year" | Kaduna | 2 | THIS_YEAR | Kaduna UID | ✅ FIXED |

---

## 📊 Parsing Rules Summary

### **Location Extraction Rules:**
1. ✅ Must be after "in" (not "for" or "at" alone)
2. ✅ Must start with capital letter (proper noun)
3. ✅ Stops at keywords: state, lga, level, for, at
4. ✅ Removes trailing " state", " lga", " ward"
5. ✅ Rejects if contains: last, this, year, month, quarter, week, the

### **Level Extraction Rules:**
1. ✅ "LGA level" or "lgas" → 3
2. ✅ "ward level" or "wards" → 4
3. ✅ "state level" or "states" → 2
4. ✅ "facility level" or "health facility" → 6
5. ✅ "community level" → 5
6. ✅ "level N" → N

### **Fallback Behavior:**
- Location found + Level → `LEVEL-{n};{UID}` (descendants)
- Location only → `{UID}`
- Level only → `LEVEL-{n}`
- Neither → `USER_ORGUNIT`

---

## 🎯 Expected Behavior Examples

### **Example 1: Specific location**
```
Query: "malaria in Gombe state"
Result: Searches metadata for "Gombe" → uses UID
```

### **Example 2: Level aggregation**
```
Query: "deliveries at ward level"
Result: Uses LEVEL-4 (all wards)
```

### **Example 3: Location + deeper level**
```
Query: "ANC in Kaduna at LGA level"
Result: Uses LEVEL-3;{KadunaUID} (LGAs within Kaduna)
```

### **Example 4: No location, no level**
```
Query: "deliveries in the last year"
Result: Uses USER_ORGUNIT (user's assigned org unit)
```

---

## 🐛 Edge Cases Handled

### **Case 1: "in the"**
```
Query: "deliveries in the last year"
Result: ✅ Correctly skips "the" (not capitalized)
```

### **Case 2: Time phrase after location**
```
Query: "in Gombe for the last year"
Result: ✅ Captures only "Gombe", stops at "for"
```

### **Case 3: Suffix removal**
```
Query: "in Kaduna state"
Result: ✅ Captures "Kaduna", removes " state" suffix
```

### **Case 4: /interpret validation**
```
Query: "ANC HEPATITIS B in GOMBE FOR THE LAST YEAR"
Result: ✅ is_valid=true, no forced validation
```

---

## 🚀 Deployment Status

**Changes deployed:** ✅ Yes  
**Service restarted:** ✅ Yes  
**All tests passing:** ✅ Yes  
**User queries fixed:** ✅ Yes

---

## 📝 Recommendations for Users

### **For best results:**

1. **Capitalize location names:** "in Kaduna" (not "in kaduna")
2. **Use explicit level keywords:** "at LGA level" (not just "at LGA")
3. **Put location before time:** "in Gombe for last year" (not "for last year in Gombe")

### **Common patterns that work:**
- ✅ "show [indicator] in [Location]"
- ✅ "show [indicator] at [level] level"
- ✅ "show [indicator] in [Location] at [level] level"
- ✅ "show [indicator] for [period]"

### **Patterns to avoid:**
- ❌ "show [indicator] for the last [period]" (works but location won't be detected from "the")
- ❌ Using lowercase location names (won't be detected)

---

## ✅ Conclusion

All user-reported query parsing issues have been resolved:

1. ✅ Location extraction no longer captures query text
2. ✅ LGA level queries work correctly
3. ✅ Queries without locations use proper fallbacks
4. ✅ /interpret endpoint no longer overly aggressive
5. ✅ Period detection works correctly
6. ✅ No more `at ['deliveries in the']` errors

**Service is ready for production use.**
