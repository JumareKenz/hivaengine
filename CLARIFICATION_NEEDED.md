# Clarification Needed: "Org Unit" Processing

**Date**: 2026-06-12 15:25 WAT

---

## User Request

> "it should understand org unit in the request and process"

---

## Current Capabilities (Already Working)

### ✅ Org Unit Search by Name
```
GET /metadata/org-units?search=Gombe
→ Returns 6 org units with "Gombe" in the name
```

### ✅ Org Unit Search by Type
```
GET /metadata/org-units?search=Local+Government
→ Returns 11 Local Government Areas
```

### ✅ Fuzzy Search
```
GET /metadata/org-units?search=facility
→ Matches both "facility" and "facilities"
```

### ✅ Multi-word Search
```
GET /metadata/org-units?search=Gombe+State
→ Finds "go Gombe State"
```

---

## Possible Interpretations

### Option 1: Natural Language Query Understanding
**User means**: "Show me org units in Gombe" should automatically:
1. Understand "org units" means use `/metadata/org-units` endpoint
2. Extract "Gombe" as the search term
3. Execute the query

**Status**: This requires the NLQ (Natural Language Query) endpoint to route requests to the correct endpoint based on intent.

**Example**:
```
User types: "show me org units in Gombe"
NLQ interprets: {
  "action": "search_org_units",
  "search": "Gombe"
}
Frontend calls: GET /metadata/org-units?search=Gombe
```

**Is this what you mean?**

---

### Option 2: Search Terms Containing "org unit"
**User means**: When searching for "org unit Gombe", recognize "org unit" as metadata type and search for "Gombe"

**Problem**: Org unit names don't contain "org unit" or "organisation unit" in them. They're named like:
- "go Gombe State"
- "go Kwami Local Government Area"  
- "go Lasanjang Community"

**Current behavior**:
```
search=org+unit+Gombe
→ Looks for items with "org" AND "unit" AND "Gombe" in name
→ Finds nothing (names don't contain "org" or "unit")
```

**Is this what you mean?**

---

### Option 3: Filter Stopwords
**User means**: Remove common words like "org", "unit", "show", "me" from search queries

**Example**:
```
User types: "org unit Gombe"
Backend filters: "org" and "unit" are stopwords
Actual search: "Gombe"
Result: 6 org units found ✅
```

**Is this what you mean?**

---

## What's Already Working

### 1. Metadata Endpoints
All metadata search endpoints work correctly:
- `/metadata/indicators?search={query}`
- `/metadata/data-elements?search={query}`
- `/metadata/org-units?search={query}`

### 2. Fuzzy Search
- Handles singular/plural: "delivery" finds "deliveries"
- Handles variants: "child" finds "children"
- Handles multi-word: "Gombe State" works

### 3. Analytics Endpoint
- `/analytics` with dx/pe/ou parameters works
- Returns helpful errors if parameters missing

### 4. Sample Endpoint
- `/metadata/cache/sample?type=org-units` works
- Accepts both `org_units` and `org-units`

---

## What Might Be Missing

### If it's NLQ Intent Recognition:
Need to enhance the NLQ endpoint to:
1. Parse user intent ("search", "show", "list")
2. Identify metadata type ("org units", "indicators", "data elements")
3. Extract search terms
4. Return structured action for frontend to execute

**Example NLQ Processing**:
```javascript
// User input
"show me org units in Gombe"

// NLQ interprets
{
  "understood": true,
  "confidence": "high",
  "actions": [{
    "type": "search_org_units",
    "search_terms": ["Gombe"],
    "endpoint": "/metadata/org-units"
  }]
}

// Frontend executes
GET /metadata/org-units?search=Gombe
```

---

## Question for You

**Please clarify what you need:**

1. ❓ Should the system understand natural language like "show me org units in Gombe" and automatically call the correct endpoint?

2. ❓ Should search terms like "org unit Gombe" filter out the words "org unit" and search only for "Gombe"?

3. ❓ Should the chat interface understand requests like "list all org units" and execute them?

4. ❓ Something else?

---

## Example Use Cases

**Please provide examples of:**

1. **What the user types/says**:
   ```
   "show me org units in Gombe"
   ```

2. **What should happen**:
   ```
   System searches org units for "Gombe" and displays results
   ```

3. **Current behavior**:
   ```
   Currently, user must manually select "Org Units" tab and search "Gombe"
   ```

---

## Next Steps

Once you clarify the requirement, I can implement:

### Option A: NLQ Intent Router
Add intelligent routing in NLQ endpoint to understand requests and route to correct metadata endpoint.

### Option B: Stopword Filtering
Filter common words ("org", "unit", "show", "list") from search queries.

### Option C: Chat Command Handler
Add special command handling in chat interface for metadata queries.

**Which option matches your need?**

---

**Status**: ✅ All current endpoints working  
**Waiting for**: Clarification on specific requirement  
**Ready to implement**: Once requirement is clear
