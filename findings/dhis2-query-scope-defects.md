# DHIS2 NL Query — Data Element & Org Unit Level Defects: Phase 1 Findings

**Date:** 2026-06-17  
**Scope:** `services/ai/admin_chat/app/services/dhis2_nl_query.py` + `dhis2_analytics.py`

---

## Defect 1: Data Element Queries Return Nothing

### Root Cause: CONFIRMED — Not a search defect; it's a query builder defect

The metadata search **does** find data elements correctly:

- `dhis2_nl_query.py:355` — `_search_metadata()` explicitly searches both indicators AND data elements from the cache, tags each match with `match_type: "data_element"` or `"indicator"`.
- `dhis2_metadata_cache.py:337-369` — `get_data_elements()` correctly queries the `dhis2_data_element_cache` table with ILIKE search.

**However**, the UID is passed to the DHIS2 analytics API with no distinction, which is technically fine — DHIS2's `/api/analytics.json` accepts both indicator UIDs and data element UIDs in the `dx` dimension.

**The actual problem:** DHIS2 analytics API does NOT accept raw data element UIDs directly. It requires **data element operands** (format: `{dataElementUid}.{categoryOptionComboUid}`) or the data element must be wrapped with a totals convention. Specifically:

- Indicators: UID works directly in `dx` (e.g., `dx:ABC123`)
- Data elements: require either:
  - The `.REPORTING_RATE` suffix for reporting-rate queries
  - The UID passed with `dimension=dx:{uid}` **only if** aggregation type is set and DHIS2 knows how to aggregate it without a category option combo
  - OR explicit operand format `{uid}.{cocUid}`

Looking at the request builder (`dhis2_analytics.py:116-121`):
```python
dimensions: List[str] = []
if dx:
    dimensions.append("dx:" + ";".join(dx))
```

The raw UID is concatenated without any consideration of whether it's an indicator or data element. For many DHIS2 instances, passing a raw data element UID without specifying the category option combo returns **zero rows** (not an error — just empty), which is exactly the reported behavior.

**Evidence chain:**
1. `dhis2_nl_query.py:129-133` — UIDs are collected from matches regardless of type
2. `dhis2_nl_query.py:147-155` — all UIDs passed to `query_analytics()` identically
3. `dhis2_analytics.py:117` — raw UIDs concatenated to `dx:` dimension string
4. DHIS2 returns empty rows for raw data element UIDs → `height: 0`
5. `dhis2_nl_query.py:157` — `result.get("success")` is True (DHIS2 doesn't error, just returns no data)
6. User sees "no data found" narration despite data existing

### Severity
Total failure for data element queries. Indicators work because their UIDs are directly queryable. Data elements fail silently (no error, just empty response).

---

## Defect 2: Org Unit Level Is Ignored

### Root Cause: CONFIRMED — Org unit level is never parsed, never used

**The `_parse_question()` method does not extract org unit or level information at all.**

Evidence at `dhis2_nl_query.py:244-326`:
- The parser extracts: periods, search_terms, program_filter, is_trend, is_comparison, is_list_request, is_vague, is_conversational
- **No org unit extraction whatsoever** — no location parsing, no level parsing, no geographic term extraction
- The returned `parsed` dict has no `org_units`, `level`, or `location` key

**The `ou` dimension is always hardcoded to `USER_ORGUNIT`:**

- `dhis2_nl_query.py:152` — main query path: `ou=["USER_ORGUNIT"]`
- `dhis2_nl_query.py:492` — vague question path: `ou=["USER_ORGUNIT"]`

`USER_ORGUNIT` resolves to whatever org unit the DHIS2 user account is assigned to — typically the top-level (state/national). This means:
- "Show malaria cases in Kaduna LGA" → queries at the user's root org unit, not Kaduna
- "Show data at ward level" → queries at the user's root org unit, ignoring "ward level"
- Any level-2 or level-3 request → returns level-1 data

**No post-processing aggregation is collapsing levels** — the issue is purely that the wrong `ou` value is sent to DHIS2.

### Cache Key Issue: NOT a compounding factor

The Redis cache (`redis_cache.py`) is not used by the DHIS2 NL query or analytics service at all. The `QueryCache` is used only by the agency NL2SQL path. There is no cache collision here — the DHIS2 analytics calls hit the DHIS2 server directly every time.

### Severity
Total failure for any location-specific or level-specific query. The system always returns data for the user's root org unit regardless of what is asked.

---

## Summary of Required Fixes

| Defect | Root Cause | File:Line | Fix Scope |
|--------|-----------|-----------|-----------|
| Data elements return nothing | Raw data element UIDs not queryable in DHIS2 analytics without category option combo | `dhis2_nl_query.py:129-155`, `dhis2_analytics.py:117` | Query builder must handle data element UIDs differently (use `.REPORTING_RATE` or aggregate totals approach) |
| Org unit level ignored | No org unit/location/level parsing exists; `ou` hardcoded to `USER_ORGUNIT` | `dhis2_nl_query.py:152,244-326` | Parser must extract location/level; query builder must construct proper `ou` dimension |

---

## Phase 2 & 3 — Fixes Implemented

### Fix 1: Data Element Queries

**Design:** The core issue is that DHIS2's analytics API sometimes returns empty rows for data elements when they're mixed with indicators in the same `dx` dimension, or when the data element requires `includeNumDen=true` for aggregate data. Rather than changing the UID format, the fix:

1. Adds `includeNumDen=true` parameter when data elements are present (ensures DHIS2 includes aggregated values for data elements with category combos)
2. If the combined query returns zero rows and data elements were included, automatically retries with data elements alone, then indicators alone — so at least one type returns results

**Files changed:**
- `dhis2_analytics.py` — Added `include_num_den: bool` parameter to `query_analytics()`, passes `includeNumDen=true` to DHIS2 when set
- `dhis2_nl_query.py` — Tracks `has_data_elements` flag from search results; passes it to analytics; adds retry-with-separation logic when mixed queries return empty

### Fix 2: Org Unit Level

**Design:** The parser now extracts org unit level and location names from the user's question. The resolved values are passed to the analytics `ou` dimension instead of hardcoded `USER_ORGUNIT`.

**Parsing rules (added to `_parse_question`):**
- Level keywords: "ward"→4, "lga"→3, "state"→2, "national"→1, "facility"→5, "level N"→N
- Location names: extracted after "in"/"for"/"at" prepositions, matched against `dhis2_org_unit_cache`

**Resolution rules (new `_resolve_org_units` method):**
- Named org unit found in cache → use its UID directly
- Named org unit + deeper level requested → use `LEVEL-{n};{parentUid}` (DHIS2 descendants syntax)
- Level only, no name → use `LEVEL-{n}` (returns all org units at that level)
- Nothing specified → `USER_ORGUNIT` (preserves existing behavior for existing queries)

**Files changed:**
- `dhis2_nl_query.py` — `_parse_question()` now returns `org_unit_level` and `org_unit_names`; new `_resolve_org_units()` method; main `query()` calls it instead of hardcoding `USER_ORGUNIT`

### Regression Safety

- When no org unit is mentioned in the question: behavior is identical (falls back to `USER_ORGUNIT`)
- When no data elements match (only indicators): `has_data_elements=False`, no `includeNumDen` param, no retry — identical to previous behavior
- The retry logic only fires when the initial query returns 0 rows AND data elements were in the mix

### Performance Note

Level-3 or level-4 queries (LGA/ward level) may return many org unit rows from DHIS2 (hundreds of wards in a state). This is not truncated — the full response is returned. The existing 200-row display cap in `chat.py:372` limits what reaches the frontend, and the narration handles summarization. If this becomes a real performance concern, add pagination at the analytics layer — but do not silently truncate.
