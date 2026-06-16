# NL2SQL Quality Issues & Fixes

**Date:** June 8, 2026  
**Service:** Admin Chat (Port 8001)  
**Component:** Universal NL2SQL Engine

---

## Issues Identified

### 1. ❌ Ambiguous Follow-up Falls Back to `SELECT 1`

**Problem:**
```
Query: "tell me about it"
Result: Single row with value 1
SQL: SELECT 1
Confidence: 10%
```

The query is genuinely ambiguous (no "it" in context), but instead of refusing gracefully, the LLM generates `SELECT 1` as a fallback. While the confidence score (0.1) correctly flags this as low-quality, **the narrative generation still dresses it up as meaningful**.

**Root Cause:**
- No explicit low-confidence threshold enforcement
- Narrative generation runs regardless of confidence
- LLM defaults to syntactically valid SQL rather than refusing

**Impact:** Hallucination risk — users may trust confident-sounding narratives on junk data.

---

### 2. ❌ Narrative Padding on Thin Results

**Problem:**
```
Answer: "...No additional trends or comparative data are available..."
```

This filler text appears repeatedly when results are sparse. It reads as defensive over-explanation rather than clean reporting.

**Root Cause:**
Located in `_narrate()` function (line ~235-280):
```python
system_prompt = (
    f"You are an expert data analyst for {context_name}.\n\n"
    "Generate a concise, clear summary from the query results provided.\n\n"
    "Rules:\n"
    "1. Use ONLY the data provided — never invent numbers or facts.\n"
    ...
)
```

The prompt doesn't explicitly prohibit filler phrases. The LLM fills space when results are minimal.

**Impact:** Reduces trust, makes responses feel AI-generated and verbose.

---

### 3. ❌ Schema Assumption: "Active Users"

**Problem:**
```
Query: "How many active users?"
Answer: "294 active users"
Reality: users table has no `status` or `active` column
```

The system counted **all users** and confidently labeled them "active" without flagging the assumption.

**Root Cause:**
1. Schema doesn't include a `status` or `active` column
2. LLM infers that "all users = active users" (reasonable but wrong)
3. Confidence score likely high (~0.8+) because `SELECT COUNT(*) FROM users` is syntactically perfect
4. No post-query validation to check if assumed columns actually exist

**Example SQL Generated:**
```sql
-- Likely generated one of these:
SELECT COUNT(*) FROM users;  -- counts all, labels as "active"
-- OR
SELECT COUNT(*) FROM users WHERE status = 'active';  -- fails if status doesn't exist
```

**Impact:** Silent misrepresentation. User trusts wrong data.

---

### 4. ❌ Inconsistent Detail Depth

**Problem:**
```
Query 1: "Which 4 wards submitted?" → Lists 4 ward names ✓
Query 2: "How many wards in Sabon Gari didn't submit?" → Returns count (7) but no names ✗
```

Symmetric questions get asymmetric answers. The first lists details, the second just counts.

**Root Cause:**
1. LLM prompt doesn't enforce consistent detail level
2. When generating SQL for "how many", LLM naturally defaults to `COUNT(*)`
3. To list the wards, it would need `SELECT ward_name FROM ... WHERE NOT IN ...`
4. Narrative generation works with whatever data it receives — if the SQL only returns a count, the narrative can only describe the count

**Example SQL difference:**
```sql
-- Query 1: Returns names
SELECT ward_name FROM submissions GROUP BY ward_name HAVING COUNT(*) > 0;

-- Query 2: Returns only count
SELECT COUNT(DISTINCT ward_id) FROM wards 
WHERE ward_id NOT IN (SELECT ward_id FROM submissions WHERE lga = 'Sabon Gari');
```

**Impact:** User experience inconsistency. Hard to compare or follow up.

---

## Proposed Fixes

### Fix 1: Low-Confidence Query Refusal

**Location:** `app/core/universal_nl2sql.py` line ~1100 (after LLM returns confidence)

**Add threshold check:**
```python
# After parsing LLM response
sql, explanation, confidence = _parse_llm_response(llm_response)

# NEW: Refuse low-confidence queries
LOW_CONFIDENCE_THRESHOLD = 0.4

if confidence < LOW_CONFIDENCE_THRESHOLD:
    return UniversalQueryResult(
        success=False,
        answer=(
            f"I couldn't confidently interpret your question (confidence: {confidence:.0%}). "
            "Could you rephrase or provide more context? "
            f"My understanding: {explanation}"
        ),
        data=None,
        sql_query=sql,  # Include for debugging
        explanation=explanation,
        confidence=confidence,
        execution_ms=int((time.monotonic() - t_start) * 1000),
        row_count=0,
        query_id=query_id,
        error="Low confidence — query refused",
        was_blocked=True,
    )
```

**Benefits:**
- Prevents `SELECT 1` junk from being presented as real data
- Teaches users to ask clearer questions
- Confidence score becomes actionable, not just metadata

---

### Fix 2: Narrative Anti-Filler Rule

**Location:** `app/core/universal_nl2sql.py` line ~235 in `_narrate()` system prompt

**Update prompt rules:**
```python
system_prompt = (
    f"You are an expert data analyst for {context_name}.\n\n"
    "Generate a concise, clear summary from the query results provided.\n\n"
    "Rules:\n"
    "1. Use ONLY the data provided — never invent numbers or facts.\n"
    "2. Format your answer naturally: lead with the key finding, then support it with\n"
    "   specific numbers from the data, then note any notable pattern if present.\n"
    "3. Keep response under 200 words.\n"
    "4. Be purely descriptive — state only what the data shows.\n"
    "5. If there are many rows, summarise the highlights (totals, top values, trends).\n"
    "6. If data is empty, state clearly that no records match the query.\n"
    "7. NEVER add filler phrases like 'No additional trends available' or\n"
    "   'More analysis would be needed'. Just answer with what's present.\n"  # NEW
    "8. If the result is a single number, state it directly without elaboration.\n"  # NEW
)
```

**Benefits:**
- Cleaner, more confident-sounding responses
- Reduces AI-generated feel
- Respects user's time

---

### Fix 3: Schema-Aware Column Validation

**Location:** Add validation step after SQL generation, before execution

**Add new validator function:**
```python
def _validate_sql_against_schema(
    sql: str,
    schema: Dict[str, Any],
    db_type: str
) -> Tuple[bool, Optional[str]]:
    """
    Check if SQL references columns that don't exist in schema.
    Returns (is_valid, warning_message).
    """
    # Extract table.column references from SQL
    # Simple regex (can be improved with SQL parser)
    import re
    
    # Find WHERE/HAVING clauses
    where_pattern = r'\b(WHERE|HAVING|ON)\s+(.+?)(?=\b(?:GROUP|ORDER|LIMIT|$))'
    clauses = re.findall(where_pattern, sql, re.IGNORECASE | re.DOTALL)
    
    warnings = []
    
    for keyword, clause in clauses:
        # Find column references (simple heuristic)
        # Look for patterns like: column_name = 'value' or table.column_name
        col_refs = re.findall(r'\b(\w+)\.(\w+)\b|\b(\w+)\s*[=<>!]', clause, re.IGNORECASE)
        
        for match in col_refs:
            table_col = match[0]  # table.column
            col_only = match[1] or match[2]  # standalone column
            
            # Check if column exists in schema
            found = False
            for table_name, table_info in schema.get('tables', {}).items():
                columns = [c['name'].lower() for c in table_info.get('columns', [])]
                if col_only and col_only.lower() in columns:
                    found = True
                    break
            
            if not found and col_only:
                # Common inference columns that might not exist
                if col_only.lower() in ['active', 'status', 'is_active', 'enabled']:
                    warnings.append(
                        f"Column '{col_only}' not found in schema. "
                        f"Query assumes it exists — results may be incorrect."
                    )
    
    return (len(warnings) == 0, warnings[0] if warnings else None)
```

**Integrate in main pipeline:**
```python
# After SQL generation, before execution
is_valid, warning = _validate_sql_against_schema(sql, schema_data, db_type)

if not is_valid:
    # Option A: Refuse query
    return UniversalQueryResult(
        success=False,
        answer=f"Query validation failed: {warning}",
        ...
        was_blocked=True,
    )
    
    # Option B: Execute but flag warning in response
    # (Chosen approach — less breaking)
```

**Benefits:**
- Catches "active users" style mismatches
- User gets explicit warning that assumption was made
- Can adjust query or accept approximation

---

### Fix 4: Enforce Consistent Detail Level

**Location:** `app/core/universal_nl2sql.py` line ~490 (SQL generation prompt)

**Update prompt rules:**
```python
RULES:
...
9. If the schema shows no relevant table for the question, set confidence to 0.1 and
   explain clearly in the explanation field.
10. When answering "how many" questions, ALSO include a list of the items if the count
    is reasonable (<50 items). Use a CTE or subquery to return both count and details.
    Example: WITH items AS (SELECT name FROM ...) 
             SELECT COUNT(*) as total, array_agg(name) as names FROM items;
```

**Alternative: Post-process narrative to detect asymmetry**
```python
# In _narrate() after generating narrative
def _enhance_narrative_with_details(
    narrative: str,
    data: List[Dict[str, Any]],
    question: str,
) -> str:
    """
    If narrative only mentions a count but data has identifiable items, append list.
    """
    # Detect count-only responses
    count_only = re.search(r'\b(\d+)\s+(wards?|users?|items?|records?)\b', narrative, re.IGNORECASE)
    
    if count_only and len(data) <= 50:
        # Check if data has a name/identifier column
        for row in data[:1]:
            name_cols = [k for k in row.keys() if 'name' in k.lower() or 'title' in k.lower() or k.lower() in ['id', 'code']]
            if name_cols:
                col = name_cols[0]
                items = [str(row[col]) for row in data if col in row]
                if items:
                    narrative += f"\n\nThey are: {', '.join(items[:20])}"
                    if len(items) > 20:
                        narrative += f" ... and {len(items) - 20} more."
                break
    
    return narrative
```

**Benefits:**
- Users get consistent level of detail
- Follow-up questions become unnecessary
- Better UX for symmetric queries

---

## Implementation Priority

1. **Fix 1 (Low-confidence refusal)** — CRITICAL, prevents hallucinations
2. **Fix 2 (Anti-filler)** — HIGH, improves UX immediately
3. **Fix 3 (Schema validation)** — MEDIUM, catches silent errors
4. **Fix 4 (Detail consistency)** — LOW, nice-to-have polish

---

## Testing Checklist

After implementing fixes:

```bash
# Test 1: Ambiguous query should refuse
curl -X POST http://localhost:8001/api/v2/platform/query \
  -H "X-API-Key: hiva-org-503cd263fc5ee4c70525b9ee2777b7e43fb5e22a883f91c308e14deb54189fc6" \
  -d '{"query": "tell me about it"}'
# Expected: success=false, error="Low confidence — query refused"

# Test 2: Simple count should not have filler
curl -X POST http://localhost:8001/api/v2/platform/query \
  -H "X-API-Key: ..." \
  -d '{"query": "How many wards?"}'
# Expected: answer="There are 11 wards." (no "no additional trends")

# Test 3: Schema mismatch warning
curl -X POST http://localhost:8001/api/v2/platform/query \
  -H "X-API-Key: ..." \
  -d '{"query": "How many active users?"}'
# Expected: warning in explanation or answer

# Test 4: Symmetric detail
curl -X POST http://localhost:8001/api/v2/platform/query \
  -H "X-API-Key: ..." \
  -d '{"query": "How many wards in Zaria didn'\''t submit?"}'
# Expected: answer includes both count AND ward names
```

---

## Additional Improvements (Future)

1. **Session context tracking** — Store last 3 queries to resolve "it", "that", "them"
2. **Confidence calibration** — Track actual success rate vs predicted confidence
3. **Schema hints** — Teach LLM common column name patterns (is_active, status_code)
4. **Post-execution validation** — Check if result makes sense given query
5. **User feedback loop** — "Was this answer helpful?" to train confidence model

---

## Code Locations

- Main engine: `/opt/hiva/services/ai/admin_chat/app/core/universal_nl2sql.py`
- Narrative generation: Line ~235-280
- SQL generation prompt: Line ~465-520
- Confidence parsing: Line ~528
- Result execution: Line ~1050-1200

---

**Summary:** All four issues are fixable with targeted prompt improvements and validation checks. No architectural changes needed. Estimated effort: 4-6 hours.
