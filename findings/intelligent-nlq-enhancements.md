# Intelligent NLQ Enhancements: Context-Aware Query Validation & Guidance

**Date:** 2026-06-17  
**Scope:** `/api/v1/portal/dhis2/nlq/interpret` + `/api/v1/portal/chat/query` (DHIS2 NL Query endpoints)

---

## Overview

Enhanced both DHIS2 NL query endpoints to provide intelligent, context-aware feedback when required fields are missing, instead of silently failing or returning generic errors.

---

## Key Enhancements

### 1. `/api/v1/portal/dhis2/nlq/interpret` — Intelligent Agent Mode

**New Request Fields:**
```typescript
{
  messages: Message[],           // Existing
  connection_id?: string,        // NEW: enables metadata access
  context?: {                    // NEW: current widget state
    selectedIndicators: Array<{id: string, name: string}>,
    selectedOrgUnits: Array<{id: string, name: string}>,
    selectedPeriod: string | null
  },
  system_prompt?: string,
  temperature: number,
  max_tokens: number
}
```

**New Response Fields:**
```typescript
{
  content: string,               // Existing LLM response
  usage: {...},                  // Existing
  model: string,                 // Existing
  latency_ms: number,            // Existing
  validation?: {                 // NEW: validation result
    is_valid: boolean,
    missing: string[],           // e.g., ["indicators", "period"]
    suggestions: Array<{
      field: string,
      message: string,
      options?: Array<{id: string, name: string, type?: string}>,
      value?: string
    }>,
    can_auto_resolve: boolean
  },
  metadata_searched?: {          // NEW: metadata search results
    suggestions: [...],
    can_auto_resolve: boolean
  }
}
```

**Intelligent Features:**

1. **Automatic Period Detection:**
   - Parses "last 3 months" → `LAST_3_MONTHS`
   - Parses "last year" → `LAST_YEAR`
   - Returns detected period in `suggestions` for frontend to auto-apply

2. **Metadata Search (when `connection_id` provided):**
   - Searches indicators and data elements matching query terms
   - Returns top 3-5 options with UIDs and names
   - Frontend can auto-populate dropdowns or show suggestions

3. **Org Unit Resolution:**
   - Extracts location names (e.g., "in Kaduna")
   - Searches org units cache
   - Returns matching org units with levels

4. **Context Enrichment:**
   - If context provided, enriches the user query with current selections
   - LLM receives: "User query: show ANC coverage\nCurrently selected indicators: ANC 1 Coverage\nCurrently selected period: LAST_YEAR"
   - Results in more contextually accurate LLM responses

**Usage Example:**
```javascript
// Frontend: NLQueryWidget component
const response = await dhis2API.askHiva({
  question: "show ANC coverage in Kaduna",
  context: {
    selectedIndicators: [],
    selectedOrgUnits: [],
    selectedPeriod: null
  }
});

// Response includes validation:
if (response.validation && !response.validation.is_valid) {
  // Show what's missing
  response.validation.missing.forEach(field => {
    const suggestion = response.validation.suggestions.find(s => s.field === field);
    if (suggestion.options) {
      // Show dropdown with options
      showSuggestionDropdown(field, suggestion.options);
    } else if (suggestion.value) {
      // Auto-apply detected value
      setSelectedPeriod(suggestion.value);
    }
  });
}
```

---

### 2. `/api/v1/portal/chat/query` — Enhanced Error Messages

**Before:**
```
Error: No data found
```

**After:**
```
No data found for your query. I searched for **2 indicator(s)** in **LAST_4_QUARTERS** at **level 3**. 

**Try:**
• verify these indicators have data for the selected period
• check if data is reported at level 3 - try a different level
```

**Enhanced "No Indicators Found" Message:**
```
I couldn't find any indicators or data elements matching **anc coverage**. 

**What you can try:**
• Use broader terms like 'malaria', 'immunization', 'ANC', 'deliveries', 'nutrition', or 'HIV'
• Check spelling - try 'antenatal' instead of 'prenatal', 'BCG' instead of 'tuberculosis vaccine'
• Use the dropdown selectors to browse available indicators
• Ask 'what data do we have?' to see all available indicators

**Common indicators:**
• ANC 1 coverage, ANC 4 coverage
• Deliveries, skilled birth attendance
• Malaria cases, malaria deaths
• BCG, Penta 3, Measles coverage
```

---

## Implementation Details

### Files Modified

1. **`app/api/v1/portal/nlq.py`:**
   - Added `_validate_query_context()` — validates query against context, searches metadata if connection_id provided
   - Added `_enrich_query_with_context()` — enriches user query with current widget state for LLM
   - Updated `NLQInterpretRequest` model with `connection_id` and `context` fields
   - Updated `NLQInterpretResponse` model with `validation` and `metadata_searched` fields
   - Modified `interpret_nlq()` endpoint to call validation and enrichment before LLM

2. **`app/services/dhis2_nl_query.py`:**
   - Enhanced empty result message (line 716) to show what was searched and provide specific suggestions
   - Enhanced "no indicators found" message (line 104) with actionable guidance and common indicator examples

### Validation Logic

The `_validate_query_context()` function:

1. **Detects intent from query:**
   - Has indicator request? (keywords: indicator, data element, metric, coverage, rate)
   - Has location request? (keywords: in, at, for, state, lga, ward, facility)
   - Has period request? (keywords: last, this, year, quarter, month)

2. **Checks current context:**
   - Are indicators already selected?
   - Are org units already selected?
   - Is period already selected?

3. **For missing fields:**
   - **Indicators:** Searches metadata cache, returns top 3-5 matches
   - **Org Units:** Extracts location name, searches org unit cache
   - **Period:** Parses period phrase ("last 3 months"), returns DHIS2 period code

4. **Returns validation:**
   - `is_valid`: false if required fields missing and can't auto-resolve
   - `missing`: array of field names
   - `suggestions`: array of suggestions with options or auto-detected values
   - `can_auto_resolve`: true if we found suggestions that frontend can apply

---

## Benefits

1. **Better User Experience:**
   - Users get actionable guidance instead of "no data found"
   - Frontend can auto-populate fields based on natural language query
   - Reduces back-and-forth between user and system

2. **Intelligent Assistance:**
   - System proactively searches metadata and suggests options
   - Period detection works without dropdown interaction
   - Context-aware responses from LLM

3. **Reduced Errors:**
   - Validation happens before query execution
   - Specific error messages guide users to correct input
   - Common indicators listed to help with discovery

---

## Testing

Test cases validated:

1. ✅ Query without context → works with fallback system prompt
2. ✅ Query with connection + empty context → detects period, flags missing indicators/orgUnits
3. ✅ Query with partial context → validates what's present, suggests what's missing
4. ✅ Empty result → provides specific feedback on what was searched and what to try
5. ✅ No indicators found → provides helpful examples and alternative search terms

---

## Frontend Integration

The frontend (NLQueryWidget) should:

1. **Pass context to `/interpret`:**
   ```javascript
   const response = await dhis2API.askHiva({
     question: userInput,
     context: {
       selectedIndicators: widget.state.selectedIndicators,
       selectedOrgUnits: widget.state.selectedOrgUnits,
       selectedPeriod: widget.state.selectedPeriod
     }
   });
   ```

2. **Handle validation results:**
   ```javascript
   if (response.validation) {
     response.validation.suggestions.forEach(suggestion => {
       if (suggestion.field === 'period' && suggestion.value) {
         // Auto-apply detected period
         widget.setSelectedPeriod(suggestion.value);
       } else if (suggestion.options) {
         // Show suggestion dropdown
         widget.showSuggestions(suggestion.field, suggestion.options);
       }
     });
   }
   ```

3. **Display helpful error messages:**
   - When `/chat/query` returns no data, show the enhanced narration with suggestions
   - Highlight missing fields in the UI
   - Provide quick-action buttons for common fixes

---

## Future Enhancements

1. **Multi-turn conversation support:**
   - Remember previous context across widget interactions
   - Allow users to refine queries ("show only January", "exclude Kaduna")

2. **Smart defaults:**
   - If user has a "home" org unit, auto-select it
   - If query is about "current" data, auto-select LAST_MONTH or THIS_YEAR

3. **Synonym expansion:**
   - Build a mapping of common Nigerian health program terms
   - "ANC" → "antenatal care", "Penta" → "pentavalent", etc.

4. **Query suggestions:**
   - When user types, show autocomplete with common query patterns
   - "Show me..." → suggestions: "malaria cases", "ANC coverage", "deliveries"

---

## Configuration

No new environment variables required. Existing settings:
- `PORTAL_JWT_SECRET` — for authentication (already configured)
- `PLATFORM_DB_URL` — for metadata cache access (already configured)
- `OPENROUTER_API_KEY` — for LLM calls (already configured)

---

## Migration Notes

**Backward Compatible:**
- `/interpret` endpoint still works without `connection_id` or `context` (falls back to basic LLM mode)
- `/chat/query` endpoint unchanged externally, only improved error messages
- No database schema changes required
- No frontend changes required to maintain existing functionality

**Recommended Updates:**
- Update frontend to pass `context` to `/interpret` for best experience
- Update frontend to handle `validation` and `metadata_searched` response fields
- Update frontend to display enhanced error messages from `/chat/query`
