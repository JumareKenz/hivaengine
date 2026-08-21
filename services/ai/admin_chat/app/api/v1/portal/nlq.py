"""
DHIS2 Intelligence — Natural Language Query (NLQ) Interpreter Endpoint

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

from app.api.v1.agency.auth import OrgUser, require_org_member_scoped
from app.services.groq_client import OpenRouterClient

# interpret_nlq/resolve_nlq_full both call an LLM to understand the question (query
# interpretation, not yet analytics execution); parse_nlq_fast is explicitly rule-based, "no LLM
# call" per its own docstring — the cheap floor tier.
_require_dhis2_nl_interpret = require_org_member_scoped(
    "dhis2", hiu_category="enterprise_intelligence", hiu_action="query_database",
)
_require_dhis2_nl_parse_fast = require_org_member_scoped(
    "dhis2", hiu_category="enterprise_intelligence", hiu_action="ask_simple_question",
)

logger = logging.getLogger("hiva.portal.nlq")

router = APIRouter()

# Import services for intelligent metadata access
from app.services.dhis2_metadata_cache import get_dhis2_metadata_cache
from app.services.dhis2_nl_query import Dhis2NaturalLanguageQuery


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
    content: str = Field(..., description="Message content")


class NLQInterpretRequest(BaseModel):
    system_prompt: Optional[str] = Field(
        None,
        description="Custom system prompt for this request (overrides default)"
    )
    messages: Optional[List[NLQMessage]] = Field(
        None,
        description="Conversation messages (typically just user query)"
    )
    question: Optional[str] = Field(
        None,
        description="User question (alternative to messages for backward compatibility)"
    )
    connection_id: Optional[str] = Field(
        None,
        description="DHIS2 connection ID for metadata access and intelligent suggestions"
    )
    context: Optional[Dict[str, Any]] = Field(
        None,
        description="Current widget context: selected org units, periods, indicators, available metadata"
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
    validation: Optional[Dict[str, Any]] = Field(
        None,
        description="Validation result with missing fields and suggestions"
    )
    metadata_searched: Optional[Dict[str, Any]] = Field(
        None,
        description="Metadata search results used to enhance response"
    )


# ── Context Validation & Enrichment Helpers ──────────────────────────────────


async def _generate_smart_search_queries(
    query: str,
    cache,
    connection_id: str,
) -> List[str]:
    """
    Use LLM to generate smart search queries by understanding healthcare terminology,
    synonyms, abbreviations, and common phrasings.

    Examples:
    - "skilled birth attendant" → ["skilled birth attendant", "SBA", "delivery skilled", "childbirth trained"]
    - "ANC coverage" → ["antenatal", "ANC", "prenatal", "pregnancy care"]
    - "malaria cases" → ["malaria", "confirmed malaria", "malaria positive"]
    """
    try:
        from app.services.groq_client import OpenRouterClient

        # Get a sample of available indicators to help the LLM understand context
        sample_indicators = await cache.get_indicators(connection_id, search=None, limit=20)
        indicator_names = [ind.get("display_name", "") for ind in sample_indicators[:10]]

        system_prompt = f"""You are a DHIS2 health data expert. Generate optimal search queries to find indicators/data elements.

Available indicators in this system (sample):
{chr(10).join([f"- {name}" for name in indicator_names if name])}

Your task: Generate 3-5 search query variations that would find indicators related to the user's question.
Consider:
1. Synonyms (e.g., ANC = antenatal = prenatal)
2. Abbreviations (e.g., TB, HIV, SBA)
3. Common phrasings (e.g., "skilled birth attendant" = "SBA" = "delivery skilled")
4. Partial matches (e.g., "delivery" for "deliveries")

Return ONLY a JSON array of search strings, no explanation:
["query1", "query2", "query3"]"""

        client = OpenRouterClient()
        response_text = await client.generate(
            prompt=f"User query: {query}\n\nGenerate search queries:",
            system_prompt=system_prompt,
            temperature=0.3,  # Some creativity but not too much
            max_tokens=200,
        )

        # Parse JSON response
        import json
        search_queries = json.loads(response_text.strip())

        if isinstance(search_queries, list) and len(search_queries) > 0:
            logger.debug(f"[NLQ] LLM generated search queries: {search_queries}")
            return search_queries[:5]  # Limit to 5 queries

    except Exception as e:
        logger.warning(f"LLM search query generation failed: {e}")

    return []


async def _rank_metadata_by_relevance(
    query: str,
    indicators: List[Dict[str, Any]],
    data_elements: List[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Use LLM to rank indicators and data elements by relevance to the user's query.
    This helps surface the most appropriate matches when multiple options exist.
    """
    try:
        from app.services.groq_client import OpenRouterClient
        import json

        # Build list of options for LLM to rank
        options = []
        for ind in indicators:
            options.append({
                "uid": ind["uid"],
                "name": ind.get("display_name", ""),
                "type": "indicator",
            })
        for de in data_elements:
            options.append({
                "uid": de["uid"],
                "name": de.get("display_name", ""),
                "type": "data_element",
            })

        if not options:
            return {"indicators": [], "data_elements": []}

        system_prompt = """You are a DHIS2 health data expert. Rank these indicators/data elements by relevance to the user's query.

Consider:
1. Exact matches (highest priority)
2. Partial matches with key terms
3. Semantic similarity (e.g., "skilled birth attendant" matches "SBA")
4. Indicators vs data elements (indicators are usually better for analytics)

Return ONLY a JSON array of UIDs in order of relevance (most relevant first):
["uid1", "uid2", "uid3"]"""

        options_text = "\n".join([f"- {opt['uid']}: {opt['name']} ({opt['type']})" for opt in options])

        client = OpenRouterClient()
        response_text = await client.generate(
            prompt=f"User query: {query}\n\nOptions:\n{options_text}\n\nRank by relevance:",
            system_prompt=system_prompt,
            temperature=0.1,
            max_tokens=300,
        )

        # Parse JSON response
        ranked_uids = json.loads(response_text.strip())

        # Reorder results based on ranking
        uid_to_option = {opt["uid"]: opt for opt in options}
        ranked_options = []
        for uid in ranked_uids:
            if uid in uid_to_option:
                ranked_options.append(uid_to_option[uid])

        # Add any missing options at the end
        for opt in options:
            if opt not in ranked_options:
                ranked_options.append(opt)

        # Split back into indicators and data elements
        ranked_indicators = []
        ranked_data_elements = []

        for opt in ranked_options:
            # Find original object
            if opt["type"] == "indicator":
                original = next((i for i in indicators if i["uid"] == opt["uid"]), None)
                if original:
                    ranked_indicators.append(original)
            else:
                original = next((d for d in data_elements if d["uid"] == opt["uid"]), None)
                if original:
                    ranked_data_elements.append(original)

        logger.debug(f"[NLQ] Ranked results: {len(ranked_indicators)} indicators, {len(ranked_data_elements)} data elements")

        return {
            "indicators": ranked_indicators,
            "data_elements": ranked_data_elements,
        }

    except Exception as e:
        logger.warning(f"LLM ranking failed: {e}")
        # Return original order
        return {"indicators": indicators, "data_elements": data_elements}


async def _fuzzy_match_org_units(
    location_query: str,
    cache,
    connection_id: str,
) -> List[Dict[str, Any]]:
    """
    Use LLM to find org units even with misspellings or partial names.

    Examples:
    - "Akko" → finds "Akko LGA", "Akko Ward", etc.
    - "Kadna" (misspelled) → finds "Kaduna State"
    - "Lagos mainland" → finds "Lagos Mainland LGA"
    """
    try:
        from app.services.groq_client import OpenRouterClient
        import json

        # Get all org units (limited sample)
        all_org_units = await cache.get_org_units(connection_id, search=None, limit=100)

        if not all_org_units:
            return []

        # Use LLM to find best matches
        org_unit_names = [ou.get("display_name", "") for ou in all_org_units]

        system_prompt = """You are a location matching expert. Find org units that best match the user's location query.

Consider:
1. Exact matches (highest priority)
2. Partial matches (e.g., "Akko" matches "Akko LGA")
3. Misspellings (e.g., "Kadna" → "Kaduna")
4. Common abbreviations (e.g., "LGA" = "Local Government Area")

Return ONLY a JSON array of the TOP 5 matching org unit names:
["name1", "name2", "name3"]"""

        org_units_text = "\n".join([f"- {name}" for name in org_unit_names[:100] if name])

        client = OpenRouterClient()
        response_text = await client.generate(
            prompt=f"Location query: {location_query}\n\nAvailable org units:\n{org_units_text}\n\nFind best matches:",
            system_prompt=system_prompt,
            temperature=0.2,
            max_tokens=200,
        )

        # Parse JSON response
        matched_names = json.loads(response_text.strip())

        # Find the actual org unit objects
        matched_org_units = []
        for name in matched_names:
            for ou in all_org_units:
                if ou.get("display_name") == name:
                    matched_org_units.append(ou)
                    break

        logger.debug(f"[NLQ] Fuzzy matched {len(matched_org_units)} org units for '{location_query}'")
        return matched_org_units[:5]

    except Exception as e:
        logger.warning(f"Fuzzy org unit matching failed: {e}")
        return []


async def _validate_query_context(
    query: str,
    context: Optional[Dict[str, Any]],
    connection_id: Optional[str],
    org_id: str,
) -> Dict[str, Any]:
    """
    Validate if the query has sufficient context to execute.
    Returns validation result with missing fields and intelligent suggestions.
    """
    query_lower = query.lower()
    validation = {
        "is_valid": True,
        "missing": [],
        "suggestions": [],
        "can_auto_resolve": False,
    }

    # Extract what the user is asking for
    # Only mark as requesting if context is explicitly about data queries
    has_data_query = any(
        term in query_lower
        for term in ["show", "display", "get", "find", "list", "what", "how many", "coverage", "rate", "cases", "data"]
    )

    # Check if indicators/metrics are being requested
    # This includes explicit mentions OR any health/analytics terms
    has_indicator_request = has_data_query and (
        any(term in query_lower for term in ["indicator", "data element", "metric", "measure"])
        or any(term in query_lower for term in ["percentage", "rate", "coverage", "ratio", "deliveries", "cases", "deaths", "births", "anc", "immunization", "malaria", "hiv", "tb"])
    )

    # Only mark location as requested if there's a location context pattern
    has_location_request = has_data_query and any(
        pattern in query_lower
        for pattern in ["in ", " at ", "state", "lga", "ward", "facility", "location", "org unit"]
    )

    has_period_request = has_data_query and any(
        term in query_lower
        for term in ["last", "this", "year", "quarter", "month", "week", "period"]
    )

    # Check context if provided
    current_indicators = context.get("selectedIndicators", []) if context else []
    current_org_units = context.get("selectedOrgUnits", []) if context else []
    current_period = context.get("selectedPeriod") if context else None

    # Validate indicators/data elements
    if has_indicator_request and not current_indicators:
        # Try to search metadata if connection_id provided
        if connection_id:
            cache = get_dhis2_metadata_cache()

            # Use LLM to generate smart search queries based on healthcare domain knowledge
            search_queries = await _generate_smart_search_queries(query, cache, connection_id)

            if not search_queries:
                # Fallback: Extract potential search terms - filter out common question words
                stopwords = {"show", "get", "list", "find", "the", "in", "at", "for", "and", "or", "what", "is", "are", "of", "by", "a", "to", "from"}
                search_terms = []
                for word in query_lower.split():
                    if word not in stopwords and len(word) > 2:  # Skip very short words
                        search_terms.append(word)

                # Try multiple search strategies
                search_queries = [
                    " ".join(search_terms[:5]),  # First 5 meaningful words
                    " ".join([w for w in search_terms if w in ["delivery", "deliveries", "birth", "skilled", "attendant", "anc", "immunization", "malaria"]]),  # Health-specific terms
                ]

                try:
                    # Search both indicators and data elements with multiple queries
                    indicators = []
                    data_elements = []

                    logger.debug(f"[NLQ] Search queries: {search_queries}")

                    for search_query in search_queries:
                        if search_query.strip():
                            logger.debug(f"[NLQ] Searching with: '{search_query}'")
                            ind = await cache.search_indicators(connection_id, search_query, limit=5)
                            data_elem = await cache.search_data_elements(connection_id, search_query, limit=5)
                            logger.debug(f"[NLQ] Found {len(ind)} indicators, {len(data_elem)} data elements")
                            indicators.extend(ind)
                            data_elements.extend(data_elem)

                    # Remove duplicates by uid
                    seen_uids = set()
                    unique_indicators = []
                    for i in indicators:
                        if i["uid"] not in seen_uids:
                            seen_uids.add(i["uid"])
                            unique_indicators.append(i)

                    indicators = unique_indicators[:10]  # Get more, then rank

                    seen_uids = set()
                    unique_data_elements = []
                    for d in data_elements:
                        if d["uid"] not in seen_uids:
                            seen_uids.add(d["uid"])
                            unique_data_elements.append(d)

                    data_elements = unique_data_elements[:10]  # Get more, then rank

                    # Use LLM to rank results by relevance
                    if indicators or data_elements:
                        ranked_results = await _rank_metadata_by_relevance(
                            query=query,
                            indicators=indicators,
                            data_elements=data_elements,
                        )
                        indicators = ranked_results["indicators"][:3]
                        data_elements = ranked_results["data_elements"][:3]

                    if indicators or data_elements:
                        validation["can_auto_resolve"] = True
                        validation["suggestions"].append({
                            "field": "indicators",
                            "message": f"Found {len(indicators)} indicators and {len(data_elements)} data elements matching your query",
                            "options": [
                                {"id": i["uid"], "name": i.get("display_name") or i.get("name", ""), "type": "indicator"}
                                for i in indicators[:3]
                            ] + [
                                {"id": d["uid"], "name": d.get("display_name") or d.get("name", ""), "type": "data_element"}
                                for d in data_elements[:3]
                            ],
                        })
                    else:
                        validation["is_valid"] = False
                        validation["missing"].append("indicators")
                        validation["suggestions"].append({
                            "field": "indicators",
                            "message": "No indicators found matching your query. Try broader terms like 'malaria', 'ANC', 'immunization'",
                        })
                except Exception as e:
                    logger.warning(f"Metadata search failed: {e}")
                    validation["missing"].append("indicators")
        else:
            validation["missing"].append("indicators")

    # Validate org units (location)
    if has_location_request and not current_org_units:
        # Extract location name from query
        location_match = re.search(r'\b(?:in|at|for)\s+([A-Za-z\s]+?)(?:\s+(?:state|lga|ward|level|last|this|year|quarter)|\s*$)', query_lower)
        if location_match and connection_id:
            location_name = location_match.group(1).strip()
            try:
                cache = get_dhis2_metadata_cache()
                org_units = await cache.search_org_units(connection_id, location_name, limit=5)

                # If no exact matches, try fuzzy matching with LLM
                if not org_units:
                    org_units = await _fuzzy_match_org_units(location_name, cache, connection_id)

                if org_units:
                    validation["can_auto_resolve"] = True
                    validation["suggestions"].append({
                        "field": "orgUnits",
                        "message": f"Found org units matching '{location_name}'",
                        "options": [
                            {"id": ou["uid"], "name": ou.get("display_name") or ou.get("name", ""), "level": ou.get("level")}
                            for ou in org_units[:5]
                        ],
                    })
                else:
                    validation["is_valid"] = False
                    validation["missing"].append("orgUnits")
                    validation["suggestions"].append({
                        "field": "orgUnits",
                        "message": f"No org units found for '{location_name}'. Please select from dropdown.",
                    })
            except Exception as e:
                logger.warning(f"Org unit search failed: {e}")
                validation["missing"].append("orgUnits")
        elif has_location_request:
            validation["missing"].append("orgUnits")

    # Validate period
    if has_period_request and not current_period:
        # Try to parse period from query
        period_map = {
            "last year": "LAST_YEAR",
            "this year": "THIS_YEAR",
            "last quarter": "LAST_QUARTER",
            "last 4 quarters": "LAST_4_QUARTERS",
            "last 12 months": "LAST_12_MONTHS",
            "last 3 months": "LAST_3_MONTHS",
            "last month": "LAST_MONTH",
            "this month": "THIS_MONTH",
        }

        for phrase, period_code in period_map.items():
            if phrase in query_lower:
                validation["can_auto_resolve"] = True
                validation["suggestions"].append({
                    "field": "period",
                    "message": f"Detected period: {phrase}",
                    "value": period_code,
                })
                break
        else:
            if has_period_request:
                validation["is_valid"] = False
                validation["missing"].append("period")
                validation["suggestions"].append({
                    "field": "period",
                    "message": "Please specify a time period (e.g., 'last year', 'last 4 quarters', 'last 3 months')",
                })

    return validation


async def _enrich_query_with_context(
    query: str,
    context: Optional[Dict[str, Any]],
    validation: Dict[str, Any],
) -> str:
    """
    Enrich the original query with context information for the LLM.
    This helps the LLM provide more accurate and context-aware responses.
    """
    enrichment_parts = [f"User query: {query}"]

    if context:
        if context.get("selectedIndicators"):
            indicators = context["selectedIndicators"]
            indicator_names = []
            for i in indicators[:5]:
                if isinstance(i, dict):
                    indicator_names.append(i.get('name', i.get('id', 'unknown')))
                else:
                    indicator_names.append(str(i))
            if indicator_names:
                enrichment_parts.append(f"\nCurrently selected indicators: {', '.join(indicator_names)}")

        if context.get("selectedOrgUnits"):
            org_units = context["selectedOrgUnits"]
            org_unit_names = []
            for ou in org_units[:5]:
                if isinstance(ou, dict):
                    org_unit_names.append(ou.get('name', ou.get('id', 'unknown')))
                else:
                    org_unit_names.append(str(ou))
            if org_unit_names:
                enrichment_parts.append(f"\nCurrently selected org units: {', '.join(org_unit_names)}")

        if context.get("selectedPeriod"):
            enrichment_parts.append(f"\nCurrently selected period: {context['selectedPeriod']}")

    if validation.get("suggestions"):
        enrichment_parts.append("\nAvailable options:")
        for suggestion in validation["suggestions"]:
            if "options" in suggestion:
                enrichment_parts.append(f"  - {suggestion['field']}: {suggestion['message']}")
                for opt in suggestion.get("options", [])[:3]:
                    enrichment_parts.append(f"    • {opt.get('name', opt.get('id'))}")
            elif "value" in suggestion:
                enrichment_parts.append(f"  - {suggestion['field']}: {suggestion['message']} ({suggestion['value']})")

    return "\n".join(enrichment_parts)


# ── Endpoint ──────────────────────────────────────────────────────────────────


@router.post(
    "/dhis2/nlq/interpret",
    response_model=NLQInterpretResponse,
    summary="Interpret natural language DHIS2 query",
)
async def interpret_nlq(
    request: NLQInterpretRequest,
    user: OrgUser = Depends(_require_dhis2_nl_interpret),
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

    # Handle backward compatibility: convert `question` to `messages` if needed
    if not request.messages and request.question:
        request.messages = [NLQMessage(role="user", content=request.question)]
        logger.info(f"Converted question to messages format: {request.question[:50]}...")

    # Log request details for debugging
    logger.info(
        f"NLQ interpret request: messages={len(request.messages) if request.messages else 0}, "
        f"question={bool(request.question)}, "
        f"connection_id={request.connection_id}, has_context={request.context is not None}, "
        f"stateless={request.stateless}"
    )

    # Validate that we have either messages or question
    if not request.messages:
        logger.warning("NLQ interpret request rejected: no messages or question provided")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Either 'messages' array or 'question' field is required"
        )

    # Validate message content
    for i, msg in enumerate(request.messages):
        if not msg.content or not msg.content.strip():
            logger.warning(f"NLQ interpret request rejected: message at index {i} has empty content")
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Message at index {i} has empty content"
            )

    # Validate request
    if request.stateless and len(request.messages) > 1:
        # In stateless mode, we only process single-turn queries
        # Multiple messages would imply conversation context
        logger.warning(
            "Stateless mode requested with %d messages; using only the last message",
            len(request.messages)
        )

    # Extract user query from messages
    user_query = request.messages[-1].content if request.messages else ""

    logger.debug(f"[NLQ] Processing request: query='{user_query[:100]}', connection_id={request.connection_id}")

    # Perform intelligent validation and enrichment if connection_id provided
    validation_result = None
    metadata_searched = None

    if request.connection_id:
        try:
            logger.debug(f"[NLQ] Running validation for connection_id={request.connection_id}")
            validation_result = await _validate_query_context(
                query=user_query,
                context=request.context,
                connection_id=request.connection_id,
                org_id=user.org_id,
            )
            logger.debug(f"[NLQ] Validation result: {validation_result}")

            # If validation found suggestions, include them in metadata_searched
            if validation_result and validation_result.get("suggestions"):
                metadata_searched = {
                    "suggestions": validation_result["suggestions"],
                    "can_auto_resolve": validation_result.get("can_auto_resolve", False),
                }
                logger.debug(f"[NLQ] Found {len(validation_result['suggestions'])} suggestions, can_auto_resolve={metadata_searched['can_auto_resolve']}")

            # Enrich the query with context for better LLM understanding
            if validation_result and (validation_result.get("suggestions") or request.context):
                enriched_query = await _enrich_query_with_context(
                    query=user_query,
                    context=request.context,
                    validation=validation_result,
                )
                # Replace the user query with enriched version
                user_query = enriched_query

        except Exception as e:
            logger.error(f"Context validation/enrichment failed: {e}", exc_info=True)
            # Continue without enrichment

    # Build messages for LLM
    llm_messages: List[Dict[str, str]] = []

    # Add system prompt - use provided one or default DHIS2 NLQ system prompt
    system_prompt_content = request.system_prompt
    if not system_prompt_content:
        # Default system prompt for DHIS2 natural language queries
        system_prompt_content = """You are the HIVA DHIS2 inline query interpreter. Parse natural language queries about DHIS2 data and respond with structured JSON.

Your response must be valid JSON with these fields:
{
  "understood": true/false,
  "confidence": "high"/"medium"/"low",
  "intent": "analytics"/"search"/"unknown",
  "actions": [
    {"type": "SET_INDICATORS", "search": "term1+term2", "metadata_type": "indicators"},
    {"type": "SET_PERIOD", "period": "LAST_YEAR"},
    {"type": "SET_ORG_UNIT", "search": "location"}
  ],
  "message": "Optional clarification or guidance for the user"
}

Available period codes: LAST_YEAR, THIS_YEAR, LAST_12_MONTHS, LAST_6_MONTHS, LAST_3_MONTHS, LAST_4_QUARTERS, LAST_MONTH, THIS_MONTH

Parse the query to extract:
1. What indicators/data elements are requested (search terms)
2. What time period is requested
3. What location/org unit is requested

Be smart about synonyms (e.g., ANC = antenatal care, delivery = childbirth, skilled birth attendant = SBA)."""

    if request.connection_id:
        system_prompt_content += "\n\nYou have access to the current widget context (selected indicators, org units, period) and metadata search results. Use this information to provide intelligent, context-aware responses. If required fields are missing, guide the user on what to select or provide."

    llm_messages.append({
        "role": "system",
        "content": system_prompt_content
    })

    # Add user message with potentially enriched content
    llm_messages.append({
        "role": "user",
        "content": user_query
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

        # Log response for debugging (debug-only: this is a normal success
        # path, not an error condition — see Milestone 14 in
        # /root/.claude/plans/splendid-conjuring-dream.md)
        logger.debug(
            f"[NLQ] interpret response: latency={latency_ms}ms, "
            f"output_tokens={int(output_tokens)}, "
            f"response_length={len(response_text)}, "
            f"response_preview={response_text[:200] if response_text else 'EMPTY'}"
        )

        return NLQInterpretResponse(
            content=response_text,
            usage={
                "input_tokens": int(input_tokens),
                "output_tokens": int(output_tokens),
                "total_tokens": int(input_tokens + output_tokens),
            },
            model=client.model,
            latency_ms=latency_ms,
            validation=validation_result,
            metadata_searched=metadata_searched,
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
    user: OrgUser = Depends(_require_dhis2_nl_parse_fast),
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
    user: OrgUser = Depends(_require_dhis2_nl_parse_fast),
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
    user: OrgUser = Depends(_require_dhis2_nl_interpret),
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

    Thin wrapper kept for call-site stability — the actual logic now lives
    in app.services.dhis2_periods.resolve_relative_period, the one shared,
    tested implementation (see Milestone 14 in
    /root/.claude/plans/splendid-conjuring-dream.md).
    """
    from app.services.dhis2_periods import resolve_relative_period

    return resolve_relative_period(period_code)
