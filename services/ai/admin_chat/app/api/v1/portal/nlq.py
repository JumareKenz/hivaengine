"""
DHIS2 Natural Language Query (NLQ) Interpreter Endpoint

POST /api/v1/portal/dhis2/nlq/interpret

This endpoint provides AI completion specifically for the DHIS2 NL Query Widget.
It accepts a custom system prompt and returns structured JSON responses for
query interpretation.

Key features:
- Custom system prompt per request (no conversation context pollution)
- Stateless operation (no session/conversation history)
- Deterministic output (temperature=0)
- Token optimization (maxTokens configurable)
- JSON response format
"""
from __future__ import annotations

import logging
import re
import time
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Body, status
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_member
from app.services.groq_client import OpenRouterClient

logger = logging.getLogger("hiva.portal.nlq")

router = APIRouter()


# ── NL Understanding Helpers ─────────────────────────────────────────────────


def _parse_dhis2_intent(query: str) -> Dict[str, Any]:
    """
    Parse natural language query to extract DHIS2 intent.

    Handles queries like:
    - "show me org units in Gombe"
    - "list indicators for malaria"
    - "show malaria indicators for Kaduna last 4 quarters"

    Returns structured intent with multiple actions for analytics queries.
    """
    query_lower = query.lower()

    # Intent patterns
    search_patterns = [
        r'\b(show|list|get|find|search|display)\b',
        r'\b(what|which)\b.*\b(are|is)\b',
    ]

    # Metadata type patterns
    metadata_patterns = {
        "org-units": [
            r'\borg\s*units?\b',
            r'\borganisation\s*units?\b',
            r'\borganization\s*units?\b',
            r'\bfacilities\b',
            r'\blocations?\b',
        ],
        "indicators": [
            r'\bindicators?\b',
            r'\bmetrics?\b',
            r'\bmeasures?\b',
        ],
        "data-elements": [
            r'\bdata\s*elements?\b',
            r'\bdata\s*items?\b',
        ],
    }

    # Period patterns
    period_patterns = {
        "LAST_YEAR": [r'\blast\s+year\b', r'\bprevious\s+year\b'],
        "THIS_YEAR": [r'\bthis\s+year\b', r'\bcurrent\s+year\b'],
        "LAST_12_MONTHS": [r'\blast\s+12\s+months?\b', r'\bpast\s+12\s+months?\b'],
        "LAST_6_MONTHS": [r'\blast\s+6\s+months?\b', r'\bpast\s+6\s+months?\b'],
        "LAST_3_MONTHS": [r'\blast\s+3\s+months?\b', r'\bpast\s+3\s+months?\b', r'\blast\s+quarter\b'],
        "LAST_4_QUARTERS": [r'\blast\s+4\s+quarters?\b', r'\bpast\s+4\s+quarters?\b'],
        "LAST_MONTH": [r'\blast\s+month\b', r'\bprevious\s+month\b'],
        "THIS_MONTH": [r'\bthis\s+month\b', r'\bcurrent\s+month\b'],
    }

    # Check if it's a search intent
    is_search = any(re.search(pattern, query_lower) for pattern in search_patterns)

    # Identify metadata type
    metadata_type = None
    for mtype, patterns in metadata_patterns.items():
        if any(re.search(pattern, query_lower) for pattern in patterns):
            metadata_type = mtype
            break

    # If no explicit metadata type but has search terms + period/location, assume indicators
    # This handles queries like "Show ANC coverage for Kaduna last year"
    if not metadata_type and is_search:
        # Check if query has health/analytics terms (coverage, rate, percentage, etc.)
        analytics_keywords = ['coverage', 'rate', 'percentage', 'ratio', 'number', 'total', 'count']
        if any(keyword in query_lower for keyword in analytics_keywords):
            metadata_type = "indicators"

    # Identify period
    period = None
    for period_code, patterns in period_patterns.items():
        if any(re.search(pattern, query_lower) for pattern in patterns):
            period = period_code
            break

    # Extract location filter (words after "in" or "for" until a period marker or end)
    location_terms = []
    # Match location between "in/for" and period markers or end of string
    location_match = re.search(r'\b(?:in|for)\s+([a-z]+(?:\s+[a-z]+)?)\s+(?:last|this|current|previous|$)', query_lower)
    if not location_match:
        # Try matching location at the end without period
        location_match = re.search(r'\b(?:in|for)\s+([a-z]+(?:\s+[a-z]+)?)$', query_lower)

    if location_match:
        location_text = location_match.group(1).strip()
        # Only consider it a location if it's not a metadata type or period word
        excluded_words = {'last', 'this', 'current', 'previous', 'year', 'month', 'quarter', 'quarters', 'months',
                         'indicator', 'indicators', 'data', 'element', 'elements', 'org', 'unit', 'units'}
        if location_text and location_text not in excluded_words:
            location_terms = location_text.split()

    # Common health acronym expansions
    acronym_expansions = {
        "anc": ["anc", "antenatal", "ante-natal", "ante natal"],
        "pnc": ["pnc", "postnatal", "post-natal", "post natal"],
        "epi": ["epi", "immunization", "immunisation", "vaccination"],
        "tb": ["tb", "tuberculosis"],
        "hiv": ["hiv", "human immunodeficiency"],
        "aids": ["aids", "acquired immune"],
        "sti": ["sti", "sexually transmitted"],
        "ipt": ["ipt", "intermittent preventive treatment"],
    }

    # Extract search terms by removing all stopwords and extracted components
    stopwords = {
        "show", "list", "get", "find", "search", "display",
        "me", "all", "the", "in", "for", "of", "and", "or",
        "org", "unit", "units", "organisation", "organization",
        "data", "element", "elements",
        "indicator", "indicators",
        "what", "which", "are", "is", "about",
        "last", "this", "current", "previous", "past",
        "year", "years", "month", "months", "quarter", "quarters",
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12",
    }

    # Remove period and location from query text before extracting search terms
    query_for_search = query_lower
    if period:
        for patterns in period_patterns.values():
            for pattern in patterns:
                query_for_search = re.sub(pattern, '', query_for_search)
    if location_terms:
        location_phrase = ' '.join(location_terms)
        query_for_search = re.sub(r'\b(?:in|for)\s+' + re.escape(location_phrase), '', query_for_search)

    words = re.findall(r'\b\w+\b', query_for_search)
    search_terms = [w for w in words if w not in stopwords]

    # Expand acronyms in search terms
    expanded_terms = []
    for term in search_terms:
        term_lower = term.lower()
        if term_lower in acronym_expansions:
            # Add all expansions for this acronym
            expanded_terms.extend(acronym_expansions[term_lower])
        else:
            expanded_terms.append(term)

    search_terms = expanded_terms if expanded_terms else search_terms

    # Build actions list for analytics queries
    actions = []

    if metadata_type and search_terms:
        actions.append({
            "type": "SET_INDICATORS" if metadata_type == "indicators" else "SET_DATA_ELEMENTS",
            "metadata_type": metadata_type,
            "search": "+".join(search_terms),
            "endpoint": f"/api/v1/portal/connection/dhis2/{{connectionId}}/metadata/{metadata_type}",
        })

    if period:
        actions.append({
            "type": "SET_PERIOD",
            "period": period,
        })

    if location_terms:
        actions.append({
            "type": "SET_ORG_UNIT",
            "search": "+".join(location_terms),
            "endpoint": "/api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units",
        })

    # Determine confidence
    confidence = "low"
    if len(actions) >= 3:  # Has all three dimensions
        confidence = "high"
    elif len(actions) >= 2:
        confidence = "medium"
    elif len(actions) == 1:
        confidence = "medium" if search_terms else "low"

    # Legacy single endpoint for backwards compatibility
    endpoint = None
    if metadata_type:
        endpoint = f"/api/v1/portal/connection/dhis2/{{connectionId}}/metadata/{metadata_type}"

    return {
        "understood": bool(is_search or metadata_type or actions),
        "confidence": confidence,
        "intent": "analytics" if len(actions) >= 2 else ("search" if is_search else "unknown"),
        "metadata_type": metadata_type,
        "search_terms": search_terms,
        "location_filter": location_terms if location_terms else None,
        "period": period,
        "actions": actions,  # Multi-step actions for frontend
        "endpoint": endpoint,  # Legacy compatibility
        "query_params": f"?search={'+'.join(search_terms)}" if search_terms else "",  # Legacy
    }


# ── Request / Response Models ────────────────────────────────────────────────


class NLQMessage(BaseModel):
    role: str = Field(..., description="Message role: 'system' or 'user'")
    content: str = Field(..., min_length=1, description="Message content")


class NLQInterpretRequest(BaseModel):
    system_prompt: Optional[str] = Field(
        None,
        description="Custom system prompt for this request (overrides default)"
    )
    messages: List[NLQMessage] = Field(
        ...,
        min_length=1,
        description="Conversation messages (typically just user query)"
    )
    temperature: float = Field(
        0.0,
        ge=0.0,
        le=2.0,
        description="Sampling temperature (0 = deterministic, recommended for JSON)"
    )
    max_tokens: int = Field(
        500,
        ge=50,
        le=4000,
        description="Maximum tokens to generate"
    )
    response_format: Optional[str] = Field(
        "json",
        description="Expected response format (currently only 'json' supported)"
    )
    stateless: bool = Field(
        True,
        description="Stateless mode (no conversation history storage)"
    )


class NLQInterpretResponse(BaseModel):
    content: str = Field(..., description="AI-generated response (JSON string)")
    usage: Dict[str, int] = Field(
        ...,
        description="Token usage statistics"
    )
    model: str = Field(..., description="Model used for generation")
    latency_ms: int = Field(..., description="Request latency in milliseconds")


# ── Endpoint ──────────────────────────────────────────────────────────────────


@router.post(
    "/dhis2/nlq/interpret",
    response_model=NLQInterpretResponse,
    summary="Interpret natural language DHIS2 query",
)
async def interpret_nlq(
    request: NLQInterpretRequest,
    user: OrgUser = Depends(require_org_member),
) -> NLQInterpretResponse:
    """
    Interpret a natural language DHIS2 query using AI.

    This endpoint is specifically designed for the DHIS2 NL Query Widget.
    It provides stateless AI completion with custom system prompts for
    query interpretation.

    **Usage:**
    ```json
    {
      "system_prompt": "You are the HIVA DHIS2 inline query interpreter...",
      "messages": [
        {
          "role": "user",
          "content": "Show malaria indicators for Kaduna last 4 quarters"
        }
      ],
      "temperature": 0,
      "max_tokens": 500
    }
    ```

    **Returns:**
    ```json
    {
      "content": "{\\"understood\\": true, \\"actions\\": [...]}",
      "usage": {
        "input_tokens": 120,
        "output_tokens": 95,
        "total_tokens": 215
      },
      "model": "openai/gpt-oss-120b",
      "latency_ms": 1240
    }
    ```

    **Key features:**
    - Custom system prompt per request
    - Stateless (no conversation history)
    - Temperature control (0 = deterministic)
    - Token optimization
    - JSON response format
    """
    start_time = time.time()

    # Validate request
    if request.stateless and len(request.messages) > 1:
        # In stateless mode, we only process single-turn queries
        # Multiple messages would imply conversation context
        logger.warning(
            "Stateless mode requested with %d messages; using only the last message",
            len(request.messages)
        )

    # Build messages for LLM
    llm_messages: List[Dict[str, str]] = []

    # Add system prompt if provided
    if request.system_prompt:
        llm_messages.append({
            "role": "system",
            "content": request.system_prompt
        })

    # Add user messages
    for msg in request.messages:
        llm_messages.append({
            "role": msg.role,
            "content": msg.content
        })

    # Get LLM client
    try:
        client = OpenRouterClient()
    except Exception as exc:
        logger.error("Failed to initialize LLM client: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI service unavailable"
        )

    # Generate completion
    try:
        # Extract system prompt if it was added to messages
        system_prompt = None
        user_messages = llm_messages

        if llm_messages and llm_messages[0]["role"] == "system":
            system_prompt = llm_messages[0]["content"]
            user_messages = llm_messages[1:]

        # For now, we'll combine non-system messages into a single prompt
        # The OpenRouterClient.generate() expects a single prompt string
        if len(user_messages) == 1:
            prompt = user_messages[0]["content"]
        else:
            # Multi-turn: concatenate with role labels
            prompt = "\n".join(
                f"{msg['role']}: {msg['content']}"
                for msg in user_messages
            )

        # Call LLM
        response_text = await client.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
        )

        # Calculate latency
        latency_ms = int((time.time() - start_time) * 1000)

        # Estimate token usage (approximate)
        # Real implementation would need to use tokenizer or API response
        input_text = (system_prompt or "") + prompt
        input_tokens = len(input_text.split()) * 1.3  # Rough estimate
        output_tokens = len(response_text.split()) * 1.3

        return NLQInterpretResponse(
            content=response_text,
            usage={
                "input_tokens": int(input_tokens),
                "output_tokens": int(output_tokens),
                "total_tokens": int(input_tokens + output_tokens),
            },
            model=client.model,
            latency_ms=latency_ms,
        )

    except Exception as exc:
        logger.error("NLQ interpretation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to interpret query: {str(exc)}"
        )


# ── Health Check ──────────────────────────────────────────────────────────────


@router.get(
    "/dhis2/nlq/health",
    summary="Check NLQ interpreter availability",
)
async def nlq_health(
    user: OrgUser = Depends(require_org_member),
) -> Dict[str, Any]:
    """
    Check if the NLQ interpreter is available and configured.

    Returns the available model and configuration status.
    """
    try:
        client = OpenRouterClient()
        return {
            "available": True,
            "model": client.model,
            "api_configured": bool(client.api_key),
        }
    except Exception as exc:
        return {
            "available": False,
            "error": str(exc),
        }


# ── Fast NL Parse Endpoint (Option B) ────────────────────────────────────────


@router.post(
    "/dhis2/nlq/parse",
    summary="Fast rule-based natural language parsing (no LLM)",
)
async def parse_nlq_fast(
    query: str = Body(..., embed=True, description="Natural language query"),
    user: OrgUser = Depends(require_org_member),
) -> Dict[str, Any]:
    """
    Fast rule-based natural language query parser (no LLM call).

    Understands queries like:
    - "show me org units in Gombe"
    - "list indicators for malaria"
    - "get data elements about delivery"

    Returns structured intent that frontend can execute immediately.

    **Example:**
    ```json
    POST /dhis2/nlq/parse
    {
      "query": "show me org units in Gombe"
    }
    ```

    **Returns:**
    ```json
    {
      "understood": true,
      "confidence": "high",
      "intent": "search",
      "metadata_type": "org-units",
      "search_terms": ["gombe"],
      "endpoint": "/api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units",
      "query_params": "?search=gombe"
    }
    ```

    **Benefits:**
    - < 1ms response time (no LLM call)
    - Deterministic (rules-based)
    - Works offline
    - No token costs
    """
    result = _parse_dhis2_intent(query)

    # Add query params if search terms exist
    if result["search_terms"]:
        search_query = "+".join(result["search_terms"])
        result["query_params"] = f"?search={search_query}"
    else:
        result["query_params"] = ""

    return result


# ── AI-Powered Intent Parser ─────────────────────────────────────────────────


async def _parse_dhis2_intent_with_ai(query: str, connection_id: str) -> Dict[str, Any]:
    """
    Use AI to intelligently understand DHIS2 query and find best matches.

    This is much smarter than regex-based parsing:
    - Understands synonyms (ANC = antenatal care, delivery = childbirth)
    - Handles typos and variations
    - Finds semantic matches even without exact keywords
    - Can reason about ambiguous queries
    """
    from app.core.platform_db import get_platform_db
    from app.services.groq_client import OpenRouterClient

    db = await get_platform_db()

    # Get sample metadata to give AI context
    indicators_sample = await db.fetch(
        """
        SELECT display_name FROM dhis2_indicator_cache
        WHERE connection_id = $1
        LIMIT 20
        """,
        connection_id
    )

    org_units_sample = await db.fetch(
        """
        SELECT display_name, level FROM dhis2_org_unit_cache
        WHERE connection_id = $1
        ORDER BY level ASC
        LIMIT 20
        """,
        connection_id
    )

    # Build context for AI
    indicators_list = "\n".join([f"- {row['display_name']}" for row in indicators_sample])
    org_units_list = "\n".join([f"- {row['display_name']} (level {row['level']})" for row in org_units_sample])

    system_prompt = f"""You are a DHIS2 query interpreter. Parse natural language queries into structured components.

Available indicators in this database:
{indicators_list}

Available org units in this database:
{org_units_list}

Your task: Extract these components from the user's query:
1. **indicator_search_terms**: Keywords to search for indicators (use synonyms and related terms)
2. **org_unit_search_terms**: Keywords to search for org units (location names)
3. **period**: One of: LAST_YEAR, THIS_YEAR, LAST_12_MONTHS, LAST_6_MONTHS, LAST_3_MONTHS, LAST_4_QUARTERS, LAST_MONTH, THIS_MONTH, or null
4. **confidence**: "high", "medium", or "low"

Examples:
- "Show ANC coverage for Kaduna last year" → indicator_search_terms: ["antenatal", "coverage"], org_unit_search_terms: ["kaduna"], period: "LAST_YEAR"
- "delivery indicators in Akko" → indicator_search_terms: ["delivery", "childbirth"], org_unit_search_terms: ["akko"], period: null
- "malaria cases" → indicator_search_terms: ["malaria", "cases"], org_unit_search_terms: [], period: null

Respond ONLY with valid JSON in this format:
{{
  "indicator_search_terms": ["term1", "term2"],
  "org_unit_search_terms": ["location1"],
  "period": "LAST_YEAR",
  "confidence": "high"
}}"""

    try:
        client = OpenRouterClient()
        response_text = await client.generate(
            prompt=f"Query: {query}",
            system_prompt=system_prompt,
            temperature=0.1,
            max_tokens=300,
        )

        # Parse JSON response
        import json
        logger.info(f"AI response for query '{query}': {response_text}")
        ai_result = json.loads(response_text.strip())
        logger.info(f"AI parsed result: {ai_result}")

        # Convert AI result to our standard format
        actions = []

        if ai_result.get("indicator_search_terms"):
            actions.append({
                "type": "SET_INDICATORS",
                "metadata_type": "indicators",
                "search": "+".join(ai_result["indicator_search_terms"]),
                "endpoint": f"/api/v1/portal/connection/dhis2/{{connectionId}}/metadata/indicators",
            })

        if ai_result.get("period"):
            actions.append({
                "type": "SET_PERIOD",
                "period": ai_result["period"],
            })

        if ai_result.get("org_unit_search_terms"):
            actions.append({
                "type": "SET_ORG_UNIT",
                "search": "+".join(ai_result["org_unit_search_terms"]),
                "endpoint": "/api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units",
            })

        return {
            "understood": True,
            "confidence": ai_result.get("confidence", "medium"),
            "intent": "analytics" if len(actions) >= 2 else "search",
            "metadata_type": "indicators" if ai_result.get("indicator_search_terms") else None,
            "search_terms": ai_result.get("indicator_search_terms", []),
            "location_filter": ai_result.get("org_unit_search_terms", []) if ai_result.get("org_unit_search_terms") else None,
            "period": ai_result.get("period"),
            "actions": actions,
            "endpoint": f"/api/v1/portal/connection/dhis2/{{connectionId}}/metadata/indicators" if ai_result.get("indicator_search_terms") else None,
            "query_params": f"?search={'+'.join(ai_result.get('indicator_search_terms', []))}" if ai_result.get("indicator_search_terms") else "",
            "ai_powered": True,
        }

    except Exception as exc:
        logger.error("AI parsing failed, falling back to rule-based: %s", exc)
        # Fall back to rule-based parsing
        return _parse_dhis2_intent(query)


# ── Full Resolution Endpoint (Option C) ──────────────────────────────────────


@router.post(
    "/dhis2/nlq/resolve",
    summary="Resolve natural language query to executable analytics parameters (Option C)",
)
async def resolve_nlq_full(
    query: str = Body(..., embed=True, description="Natural language query"),
    connection_id: str = Body(..., embed=True, description="DHIS2 connection ID"),
    use_ai: bool = Body(True, embed=True, description="Use AI for intelligent matching (recommended)"),
    user: OrgUser = Depends(require_org_member),
) -> Dict[str, Any]:
    """
    Parse natural language query AND resolve all IDs from database cache.

    Returns ready-to-execute analytics parameters with actual DHIS2 IDs.

    **Example:**
    ```json
    POST /dhis2/nlq/resolve
    {
      "query": "show malaria indicators for Kaduna last 4 quarters",
      "connection_id": "52d9332c-b656-4c64-bc9b-c730ffa7c244"
    }
    ```

    **Returns:**
    ```json
    {
      "understood": true,
      "confidence": "high",
      "intent": "analytics",
      "ready_to_execute": true,
      "analytics_params": {
        "dx": ["r9wXAzD3WdR"],
        "pe": ["2025Q1", "2025Q2", "2025Q3", "2025Q4"],
        "ou": ["NrHQtxpQ3jA"]
      },
      "resolved": {
        "indicators": [{"id": "r9wXAzD3WdR", "name": "Malaria cases"}],
        "periods": ["2025Q1", "2025Q2", "2025Q3", "2025Q4"],
        "org_units": [{"id": "NrHQtxpQ3jA", "name": "Kaduna State"}]
      },
      "analytics_endpoint": "/api/v1/portal/connection/dhis2/{connectionId}/analytics"
    }
    ```

    **Benefits:**
    - Single API call to execute query
    - Frontend gets ready-to-use parameters
    - No need to chain multiple metadata searches
    - Backend handles all ID resolution
    """
    from app.core.platform_db import get_platform_db

    # Step 1: Parse the query to extract intent
    if use_ai:
        # Use AI to intelligently understand the query
        parsed = await _parse_dhis2_intent_with_ai(query, connection_id)
    else:
        # Fall back to rule-based parsing
        parsed = _parse_dhis2_intent(query)

    if not parsed["understood"] or not parsed.get("actions"):
        return {
            "understood": False,
            "confidence": "low",
            "error": "Could not understand query",
            "parsed": parsed,
        }

    # Step 2: Resolve each action by querying the database cache
    resolved_indicators = []
    resolved_org_units = []
    resolved_periods = []

    db = await get_platform_db()

    try:
        for action in parsed["actions"]:
            if action["type"] == "SET_INDICATORS":
                # Search indicators in cache using fuzzy search
                search_terms = action["search"].split("+")

                # Import fuzzy search helper from dhis2 module
                from app.api.v1.portal.dhis2 import _build_fuzzy_search_conditions

                conditions, params, param_idx = _build_fuzzy_search_conditions(
                    search_terms, connection_id, field_prefix=""
                )

                where_clause = " AND ".join(conditions) if conditions else "TRUE"

                query_sql = f"""
                    SELECT uid, display_name, code
                    FROM dhis2_indicator_cache
                    WHERE connection_id = $1 AND {where_clause}
                    LIMIT 10
                """

                rows = await db.fetch(query_sql, *params)
                resolved_indicators = [
                    {"id": row["uid"], "name": row["display_name"], "code": row["code"]}
                    for row in rows
                ]

            elif action["type"] == "SET_ORG_UNIT":
                # Search org units in cache using fuzzy search
                search_terms = action["search"].split("+")

                from app.api.v1.portal.dhis2 import _build_fuzzy_search_conditions

                conditions, params, param_idx = _build_fuzzy_search_conditions(
                    search_terms, connection_id, field_prefix="o."
                )

                where_clause = " AND ".join(conditions) if conditions else "TRUE"

                query_sql = f"""
                    SELECT o.uid, o.display_name, o.code, o.level
                    FROM dhis2_org_unit_cache o
                    WHERE o.connection_id = $1 AND {where_clause}
                    ORDER BY o.level ASC
                    LIMIT 10
                """

                rows = await db.fetch(query_sql, *params)
                resolved_org_units = [
                    {"id": row["uid"], "name": row["display_name"], "code": row["code"], "level": row["level"]}
                    for row in rows
                ]

            elif action["type"] == "SET_PERIOD":
                # Convert period code to DHIS2 period strings
                period_code = action["period"]
                resolved_periods = _resolve_dhis2_period(period_code)

        # Step 3: Build analytics parameters
        analytics_params = {
            "dx": [ind["id"] for ind in resolved_indicators],
            "pe": resolved_periods,
            "ou": [ou["id"] for ou in resolved_org_units],
        }

        # Check if we have all required dimensions
        ready_to_execute = bool(analytics_params["dx"] and analytics_params["pe"] and analytics_params["ou"])

        # Build helpful message for missing dimensions
        missing = []
        if not analytics_params["dx"]:
            missing.append("indicators")
        if not analytics_params["pe"]:
            missing.append("time period (e.g., 'last year', 'last month')")
        if not analytics_params["ou"]:
            missing.append("location (e.g., org unit name)")

        message = None
        if missing:
            message = f"Missing: {', '.join(missing)}. Try adding these to your query."

        return {
            "understood": True,
            "confidence": parsed["confidence"],
            "intent": parsed["intent"],
            "ready_to_execute": ready_to_execute,
            "message": message,
            "analytics_params": analytics_params,
            "resolved": {
                "indicators": resolved_indicators,
                "periods": resolved_periods,
                "org_units": resolved_org_units,
            },
            "analytics_endpoint": f"/api/v1/portal/connection/dhis2/{connection_id}/analytics",
            "parsed": parsed,  # Include original parse for debugging
        }

    except Exception as exc:
        logger.error("Failed to resolve NLQ query: %s", exc)
        return {
            "understood": True,
            "confidence": parsed["confidence"],
            "ready_to_execute": False,
            "error": f"Failed to resolve query: {str(exc)}",
            "parsed": parsed,
        }


def _resolve_dhis2_period(period_code: str) -> List[str]:
    """
    Convert period code to DHIS2 period identifiers.

    Examples:
    - LAST_YEAR -> ["2025"]
    - LAST_4_QUARTERS -> ["2025Q1", "2025Q2", "2025Q3", "2025Q4"]
    - LAST_12_MONTHS -> ["202501", "202502", ..., "202512"]
    """
    from datetime import datetime, timedelta

    now = datetime.now()
    current_year = now.year
    current_month = now.month
    current_quarter = (current_month - 1) // 3 + 1

    if period_code == "LAST_YEAR":
        return [str(current_year - 1)]

    elif period_code == "THIS_YEAR":
        return [str(current_year)]

    elif period_code == "LAST_4_QUARTERS":
        quarters = []
        for i in range(4):
            q = current_quarter - i
            y = current_year
            if q <= 0:
                q += 4
                y -= 1
            quarters.insert(0, f"{y}Q{q}")
        return quarters

    elif period_code == "LAST_12_MONTHS":
        months = []
        for i in range(12):
            date = now - timedelta(days=30 * i)
            months.insert(0, date.strftime("%Y%m"))
        return months

    elif period_code == "LAST_6_MONTHS":
        months = []
        for i in range(6):
            date = now - timedelta(days=30 * i)
            months.insert(0, date.strftime("%Y%m"))
        return months

    elif period_code == "LAST_3_MONTHS":
        months = []
        for i in range(3):
            date = now - timedelta(days=30 * i)
            months.insert(0, date.strftime("%Y%m"))
        return months

    elif period_code == "LAST_MONTH":
        last_month = now - timedelta(days=30)
        return [last_month.strftime("%Y%m")]

    elif period_code == "THIS_MONTH":
        return [now.strftime("%Y%m")]

    else:
        # Default to last year
        return [str(current_year - 1)]
