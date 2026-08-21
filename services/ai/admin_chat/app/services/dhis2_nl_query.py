"""
DHIS2 Natural Language Query Service - Enhanced Version. Part of DHIS2 Intelligence.

Translates natural language questions into DHIS2 analytics API parameters,
executes the query, and narrates results.

Enhanced to handle:
- Vague questions ("show everything")
- Program identification (TB, Malaria, Immunization, etc.)
- Multiple indicators in one query
- Questions about available data ("what do we have")
- Better fallback behavior when no exact match
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.services.dhis2_analytics import get_dhis2_analytics
from app.services.dhis2_metadata_cache import get_dhis2_metadata_cache

logger = logging.getLogger("hiva.dhis2_nl_query")

# Period patterns. Values here are DHIS2's built-in *relative* period
# keywords (e.g. "LAST_4_QUARTERS") which the DHIS2 analytics API resolves
# server-side against the current date — no local date math needed for these.
PERIOD_PATTERNS = {
    "last month": "LAST_MONTH",
    "this month": "THIS_MONTH",
    "last 3 months": "LAST_3_MONTHS",
    "last 6 months": "LAST_6_MONTHS",
    "last 12 months": "LAST_12_MONTHS",
    "last year": "LAST_YEAR",
    "this year": "THIS_YEAR",
    "last quarter": "LAST_QUARTER",
    "this quarter": "THIS_QUARTER",
    "last 4 quarters": "LAST_4_QUARTERS",
    "this financial year": "THIS_FINANCIAL_YEAR",
    "last financial year": "LAST_FINANCIAL_YEAR",
}

# Bare "q1".."q4" references need an explicit year to become a valid DHIS2
# period identifier (unlike the relative keywords above) — resolved against
# the current year at parse time rather than a fixed year (see
# _resolve_bare_quarter_period). Previously hardcoded to "2024Qn", which
# silently returned stale data once the year moved on; see Milestone 11 in
# /root/.claude/plans/splendid-conjuring-dream.md.
BARE_QUARTER_PATTERNS = {
    "q1": 1,
    "q2": 2,
    "q3": 3,
    "q4": 4,
}


def _resolve_bare_quarter_period(quarter: int, now: Optional[datetime] = None) -> str:
    """Resolve a bare quarter reference ('q1'..'q4') to the current year's DHIS2 period code."""
    year = (now or datetime.now()).year
    return f"{year}Q{quarter}"

# Program keywords mapping to common indicator patterns
PROGRAM_KEYWORDS = {
    "tb": ["tb", "tuberculosis", "rifampicin", " MDR", "XDR"],
    "malaria": ["malaria", "fever", "confirm", "rdt", "act"],
    "immunization": ["immun", "vaccine", "measles", "bcg", "polio", "pentavalent", "dtp", " Rota", "pcv", "ipv"],
    "mnch": ["anc", "delivery", "pncd", "maternal", "newborn", "child", "under5", "under five"],
    "nutrition": ["nutrition", "gam", "sam", "muac", "wasting", "stunting"],
    "hiv": ["hiv", "aids", "art", "hts", "pmtct", "tx_", "prep", "pep"],
    "covid": ["covid", "corona", "vaccin", "pcr", "antigen"],
    "screening": ["screen", "cervical", "cancer", "hypertension", "diabetes"],
    "wash": ["water", "sanitation", "hygiene", "latrine"],
}

# Common indicator suffixes/patterns
INDICATOR_PATTERNS = [
    "cases", "deaths", "positive", "negative", "total",
    "coverage", "rate", "percentage", "proportion",
    "new", "current", "active", "treated", "tested",
    "suspect", "confirmed", "probable", "death",
]


class Dhis2NaturalLanguageQuery:
    """Enhanced service for natural language queries against DHIS2."""

    def __init__(self):
        self._analytics = get_dhis2_analytics()
        self._cache = get_dhis2_metadata_cache()

    async def query(
        self,
        connection_id: str,
        org_id: str,
        question: str,
    ) -> Dict[str, Any]:
        """Process a natural language question and return results."""

        # Step 1: Parse question comprehensively
        parsed = self._parse_question(question)
        logger.info(f"Parsed question: {parsed}")

        # Step 2: Handle conversational/non-data queries
        if parsed.get("is_conversational"):
            return await self._handle_conversational(parsed)

        # Step 3: Handle special cases
        if parsed.get("is_list_request"):
            return await self._handle_list_request(connection_id, parsed)

        if parsed.get("is_vague"):
            return await self._handle_vague_question(connection_id, org_id, parsed)

        # Step 4: Search for matching indicators/data elements
        matches = await self._search_metadata(
            connection_id,
            parsed.get("search_terms", []),
            parsed.get("program_filter"),
            limit=15,
        )

        if not matches:
            # No metadata matched the search terms — tell the user rather than
            # silently returning default/unrelated indicators.
            search_terms_used = parsed.get("search_terms", [])
            helpful_message = (
                f"I couldn't find any indicators or data elements matching **{' '.join(search_terms_used[:3])}**. "
                "\n\n**What you can try:**\n"
                "• Use broader terms like 'malaria', 'immunization', 'ANC', 'deliveries', 'nutrition', or 'HIV'\n"
                "• Check spelling - try 'antenatal' instead of 'prenatal', 'BCG' instead of 'tuberculosis vaccine'\n"
                "• Use the dropdown selectors to browse available indicators\n"
                "• Ask 'what data do we have?' to see all available indicators\n"
                "\n**Common indicators:**\n"
                "• ANC 1 coverage, ANC 4 coverage\n"
                "• Deliveries, skilled birth attendance\n"
                "• Malaria cases, malaria deaths\n"
                "• BCG, Penta 3, Measles coverage"
            )
            return {
                "success": True,
                "narration": helpful_message,
                "rows": [],
                "headers": [],
                "row_count": 0,
                "parsed": parsed,
            }

        if not matches:
            return {
                "success": False,
                "error": "No matching indicators or data elements found for your query. Try using broader terms or check that metadata has been synced for this connection.",
                "parsed": parsed,
            }

        # Step 4: Build query with UIDs (up to 100 indicators/data elements)
        # Separate indicators from data elements for correct dx construction
        dx_codes = []
        has_data_elements = False
        for match in matches[:100]:
            uid = match.get("uid")
            if not uid:
                continue
            dx_codes.append(uid)
            if match.get("match_type") == "data_element":
                has_data_elements = True

        if not dx_codes:
            return {
                "success": False,
                "error": "Could not resolve indicators to identifiers. Try using the dropdown selectors.",
                "parsed": parsed,
            }

        # Step 5: Determine periods (default to last 4 quarters if none specified)
        pe_codes = parsed.get("periods") or ["LAST_4_QUARTERS"]
        if parsed.get("is_trend"):
            pe_codes = ["LAST_4_QUARTERS"]

        # Step 5b: Resolve org units from parsed location/level
        ou_codes = await self._resolve_org_units(
            connection_id, parsed.get("org_unit_names"), parsed.get("org_unit_level")
        )

        # Step 6: Execute query using UIDs (default inputIdScheme)
        result = await self._analytics.query_analytics(
            connection_id=connection_id,
            org_id=org_id,
            dx=dx_codes,
            pe=pe_codes,
            ou=ou_codes,
            skip_meta=False,
            output_id_scheme="NAME",
            include_num_den=has_data_elements,
        )

        # Step 6b: If mixed query returned no rows and we have data elements,
        # retry with only data element UIDs using aggregationType override.
        # DHIS2 sometimes fails to aggregate data elements when mixed with indicators.
        if result.get("success") and result.get("height", 0) == 0 and has_data_elements:
            de_uids = [m["uid"] for m in matches[:100] if m.get("match_type") == "data_element" and m.get("uid")]
            ind_uids = [m["uid"] for m in matches[:100] if m.get("match_type") == "indicator" and m.get("uid")]

            # Try data elements alone first
            if de_uids:
                de_result = await self._analytics.query_analytics(
                    connection_id=connection_id,
                    org_id=org_id,
                    dx=de_uids,
                    pe=pe_codes,
                    ou=ou_codes,
                    skip_meta=False,
                    output_id_scheme="NAME",
                    include_num_den=True,
                )
                if de_result.get("success") and de_result.get("height", 0) > 0:
                    result = de_result
                    dx_codes = de_uids

            # If still empty and we have indicators, try indicators alone
            if result.get("height", 0) == 0 and ind_uids:
                ind_result = await self._analytics.query_analytics(
                    connection_id=connection_id,
                    org_id=org_id,
                    dx=ind_uids,
                    pe=pe_codes,
                    ou=ou_codes,
                    skip_meta=False,
                    output_id_scheme="NAME",
                )
                if ind_result.get("success") and ind_result.get("height", 0) > 0:
                    result = ind_result
                    dx_codes = ind_uids

        if not result.get("success"):
            raw_error = result.get("error", "")
            if "date" in raw_error.lower() or "period" in raw_error.lower():
                friendly_error = "No data found for the specified time period. Try asking for 'last quarter' or 'this year'."
            elif "dimension" in raw_error.lower():
                friendly_error = "The selected indicators could not be queried. Try rephrasing or use the dropdown selectors."
            elif "authentication" in raw_error.lower() or "credentials" in raw_error.lower():
                friendly_error = "Unable to connect to DHIS2. Please check your connection settings."
            else:
                friendly_error = "Query could not be completed. Try rephrasing your question or selecting specific indicators from the dropdowns."
            logger.warning(f"DHIS2 analytics error: {raw_error}")
            return {
                "success": False,
                "error": friendly_error,
                "parsed": parsed,
            }

        # Step 7: Generate narration
        narration, narration_source = await self._narrate_results(
            question=question,
            parsed=parsed,
            query_result=result,
            matches=matches,
        )

        return {
            "success": True,
            "question": question,
            "parsed": parsed,
            "dx_codes": dx_codes,
            "indicator_names": [m.get("display_name", m.get("code", "")) for m in matches[:5]],
            "pe_codes": pe_codes,
            "headers": result.get("headers", []),
            "rows": result.get("rows", []),
            "metadata": result.get("metadata", {}),
            "narration": narration,
            "narration_source": narration_source,
            "row_count": result.get("height", 0),
            "suggestions": self._generate_suggestions(matches),
        }

    async def _handle_conversational(self, parsed: Dict[str, Any]) -> Dict[str, Any]:
        """Return a helpful response for non-data queries."""
        fallback_narration = (
            "Hello! I'm your DHIS2 data assistant. Ask me questions about your health data, such as:\n"
            "• \"How many deliveries this year?\"\n"
            "• \"Show me malaria cases last quarter\"\n"
            "• \"Immunization coverage for last 6 months\"\n"
            "• \"What data do we have?\"\n\n"
            "I can query indicators, data elements, and show trends across time periods."
        )

        try:
            from app.services.groq_client import groq_client

            system_prompt = (
                "You are HIVA, a warm and professional health intelligence assistant for "
                "Nigerian health administrators and frontline workers. The user just greeted "
                "you or asked what you can do. Introduce yourself briefly — mention you help "
                "with health data insights, trends, and recommendations. Weave in 2-3 example "
                "questions relevant to Nigerian health programs (MNCH, malaria, immunization) "
                "naturally within your response, not as a bullet list. Keep it under 80 words. "
                "Be welcoming and confident."
            )

            narration = await groq_client.generate(
                prompt="The user said hello or asked for help. Introduce yourself.",
                system_prompt=system_prompt,
                temperature=0.5,
                max_tokens=150,
            )
            narration = narration.strip()
            if not narration:
                narration = fallback_narration
        except Exception as exc:
            logger.warning("LLM greeting failed, using fallback: %s", exc)
            narration = fallback_narration

        return {
            "success": True,
            "narration": narration,
            "rows": [],
            "headers": [],
            "row_count": 0,
            "parsed": parsed,
        }

    def _parse_question(self, question: str) -> Dict[str, Any]:
        """Comprehensive question parsing."""
        question_lower = question.lower().strip()

        # Detect conversational/greeting queries (not data requests)
        conversational_patterns = [
            "hello", "hi", "hey", "good morning", "good afternoon",
            "good evening", "how are you", "what's up", "whats up",
            "thanks", "thank you", "bye", "goodbye", "ok", "okay",
            "help", "who are you", "what can you do",
        ]
        is_conversational = (
            any(question_lower == p or question_lower.startswith(p + " ") or question_lower.startswith(p + ",")
                for p in conversational_patterns)
            or len(question_lower.split()) <= 2 and not any(
                kw in question_lower for keywords in PROGRAM_KEYWORDS.values() for kw in keywords
            )
        )

        # Check for special question types
        is_list_request = any(
            pattern in question_lower
            for pattern in ["what do we have", "what data", "list all", "show all", "available"]
        )

        is_vague = any(
            pattern in question_lower
            for pattern in ["everything", "all data", "general", "overview", "summary"]
        )

        # Extract periods
        periods = []
        for pattern, period_code in PERIOD_PATTERNS.items():
            if pattern in question_lower:
                periods.append(period_code)
        for pattern, quarter_num in BARE_QUARTER_PATTERNS.items():
            if pattern in question_lower:
                periods.append(_resolve_bare_quarter_period(quarter_num))

        # Detect if asking for trend
        is_trend = any(
            pattern in question_lower
            for pattern in ["trend", "over time", "historical", "change", "comparison"]
        )

        # Detect if asking for comparison
        is_comparison = any(
            pattern in question_lower
            for pattern in ["compare", "vs", "versus", "difference", "instead of"]
        )

        # Extract program filter
        program_filter = None
        for program, keywords in PROGRAM_KEYWORDS.items():
            if any(kw in question_lower for kw in keywords):
                program_filter = program
                break

        # Extract org unit level references
        import re
        org_unit_level = None
        org_unit_names = []

        level_patterns = [
            (r'\blevel\s*(\d)\b', lambda m: int(m.group(1))),
            (r'\bhealth\s*facilit(y|ies)\b', lambda m: 6),
            (r'\bfacility\s*level\b', lambda m: 6),
            (r'\bfacilities\b', lambda m: 6),
            (r'\bcommunity\s*level\b', lambda m: 5),
            (r'\bcommunities\b', lambda m: 5),
            (r'\bward\s*level\b', lambda m: 4),
            (r'\bwards?\b', lambda m: 4),
            (r'\blga\s*level\b', lambda m: 3),
            (r'\blgas?\b', lambda m: 3),
            (r'\bstate\s*level\b', lambda m: 2),
            (r'\bstates?\b', lambda m: 2),
            (r'\bnational\s*level\b', lambda m: 1),
            (r'\bnational\b', lambda m: 1),
        ]
        for pattern, extractor in level_patterns:
            match = re.search(pattern, question_lower)
            if match:
                org_unit_level = extractor(match)
                break

        # Extract location names (after "in" prepositions, only proper nouns before keywords or end)
        # Match pattern: "in <Capitalized Word(s)>" followed by space and keyword OR end of text
        # Use non-greedy matching and stop at first keyword
        location_match = re.search(
            r'\bin\s+([A-Z][A-Za-z\s]{2,25}?)(?:\s+(?:state|lga|ward|facility|level|for|in|at|during|over)|$)',
            question,
            re.IGNORECASE,
        )
        if location_match:
            candidate = location_match.group(1).strip()
            # Remove trailing "state", "lga" etc if captured
            for suffix in [" state", " lga", " ward", " facility"]:
                if candidate.lower().endswith(suffix):
                    candidate = candidate[:-len(suffix)].strip()

            # Exclude if it's just a time phrase or contains time words
            time_words = {"last", "this", "current", "previous", "year", "month", "quarter", "week", "the"}
            if candidate and not any(word in candidate.lower().split() for word in time_words):
                org_unit_names = [candidate]

        # Extract search terms (all relevant words)
        stop_words = {
            "show", "what", "how", "many", "total", "give", "me", "the", "a", "an",
            "is", "are", "was", "were", "in", "for", "of", "to", "with", "by",
            "and", "or", "but", "at", "from", "this", "that", "these", "those",
            "please", "could", "would", "should", "can", "may", "might",
            "last", "this", "next", "all", "every",
            "hello", "hi", "hey", "there", "thanks", "thank", "you",
            "tell", "about", "get", "number", "much", "data",
            "level", "ward", "lga", "state", "national", "facility",
        }

        words = question_lower.split()
        search_terms = [w for w in words if w not in stop_words and len(w) > 2]

        # Remove extracted location names from search terms
        if org_unit_names:
            location_words = set(org_unit_names[0].lower().split())
            search_terms = [t for t in search_terms if t not in location_words]

        # Add program terms to search
        if program_filter:
            search_terms.extend(PROGRAM_KEYWORDS[program_filter])

        return {
            "periods": periods,
            "search_terms": search_terms,
            "program_filter": program_filter,
            "is_trend": is_trend,
            "is_comparison": is_comparison,
            "is_list_request": is_list_request,
            "is_vague": is_vague,
            "is_conversational": is_conversational,
            "org_unit_level": org_unit_level,
            "org_unit_names": org_unit_names,
        }

    async def _search_metadata(
        self,
        connection_id: str,
        search_terms: List[str],
        program_filter: Optional[str],
        limit: int = 15,
    ) -> List[Dict[str, Any]]:
        """Search metadata for matching indicators/data elements."""
        
        all_matches = []
        seen_ids = set()

        # Search for each term
        for term in search_terms[:5]:  # Limit searches
            if len(term) < 2:
                continue
                
            # Search indicators
            indicators = await self._cache.get_indicators(connection_id, term, limit=10)
            for ind in indicators:
                if ind["uid"] not in seen_ids:
                    ind["match_type"] = "indicator"
                    ind["match_term"] = term
                    all_matches.append(ind)
                    seen_ids.add(ind["uid"])

            # Search data elements
            data_elements = await self._cache.get_data_elements(connection_id, term, limit=10)
            for de in data_elements:
                if de["uid"] not in seen_ids:
                    de["match_type"] = "data_element"
                    de["match_term"] = term
                    all_matches.append(de)
                    seen_ids.add(de["uid"])

        # If we have a program filter, prioritize matching indicators
        if program_filter:
            # Reorder to prioritize program matches
            def sort_key(item):
                is_program = item.get("match_term", "").lower() in PROGRAM_KEYWORDS.get(program_filter, [])
                return (not is_program, item.get("display_name", ""))
            
            all_matches.sort(key=sort_key)

        return all_matches[:limit]

    async def _resolve_org_units(
        self,
        connection_id: str,
        org_unit_names: Optional[List[str]],
        org_unit_level: Optional[int],
    ) -> List[str]:
        """
        Resolve parsed org unit names/levels to DHIS2 ou dimension values.

        Returns a list of ou dimension tokens:
        - Specific org unit UIDs if a name was matched
        - "LEVEL-{n}" if a level was requested (optionally scoped to a matched parent)
        - ["USER_ORGUNIT"] as fallback when nothing was specified
        """
        ou_codes: List[str] = []

        # Try to resolve named org units from cache
        if org_unit_names:
            for name in org_unit_names:
                matches = await self._cache.get_org_units(connection_id, search=name, limit=5)
                if matches:
                    # Take the best match (shortest name that contains the search = most specific)
                    best = min(matches, key=lambda m: len(m.get("display_name", "")))
                    uid = best.get("uid")
                    matched_level = best.get("level")
                    if uid:
                        if org_unit_level and org_unit_level > (matched_level or 1):
                            # User wants children at a deeper level within this parent
                            ou_codes.append(f"LEVEL-{org_unit_level};{uid}")
                        else:
                            ou_codes.append(uid)

        # If only a level was specified (no named org unit), use LEVEL-n
        if not ou_codes and org_unit_level:
            ou_codes.append(f"LEVEL-{org_unit_level}")

        # Fallback
        if not ou_codes:
            ou_codes.append("USER_ORGUNIT")

        return ou_codes

    async def _get_default_indicators(
        self, connection_id: str
    ) -> List[Dict[str, Any]]:
        """Get default/recent indicators when no search matches."""
        indicators = await self._cache.get_indicators(connection_id, limit=10)
        if indicators:
            return indicators
        
        data_elements = await self._cache.get_data_elements(connection_id, limit=10)
        return data_elements

    async def _handle_list_request(
        self, connection_id: str, parsed: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Handle 'what data do we have' type questions."""
        
        indicators = await self._cache.get_indicators(connection_id, limit=50)
        data_elements = await self._cache.get_data_elements(connection_id, limit=30)
        org_units = await self._cache.get_org_units(connection_id, limit=20)

        # Group by program type based on names
        by_program = {prog: [] for prog in PROGRAM_KEYWORDS}
        by_program["other"] = []

        for ind in indicators:
            name = ind.get("display_name", "").lower()
            assigned = False
            for prog, keywords in PROGRAM_KEYWORDS.items():
                if any(kw in name for kw in keywords):
                    by_program[prog].append(ind)
                    assigned = True
                    break
            if not assigned:
                by_program["other"].append(ind)

        summary = []
        for prog, items in by_program.items():
            if items:
                summary.append({
                    "program": prog.upper(),
                    "count": len(items),
                    "examples": [f"{i.get('display_name', i.get('code'))}" for i in items[:3]]
                })

        if not indicators and not data_elements:
            narration = "No metadata is available for this connection yet. Please use the refresh button to sync your DHIS2 metadata."
        else:
            fallback_narration = f"Found {len(indicators)} indicators and {len(data_elements)} data elements in your DHIS2. "
            fallback_narration += f"Covering {len(org_units)} organisation units. "
            if summary:
                fallback_narration += "Available programs: " + ", ".join([s["program"] for s in summary if s["count"] > 0])

            try:
                from app.services.groq_client import groq_client

                program_names = [s["program"] for s in summary if s["count"] > 0]
                system_prompt = (
                    "You are HIVA, a professional and helpful health intelligence assistant. "
                    "The user asked what data is available. Respond conversationally — tell them "
                    "what they have access to and briefly suggest what kinds of questions they "
                    "can ask. Keep it under 80 words. Be warm and encouraging."
                )
                user_prompt = (
                    f"This DHIS2 instance has {len(indicators)} indicators and "
                    f"{len(data_elements)} data elements across {len(org_units)} "
                    f"organisation units. Programs available: {', '.join(program_names) or 'general'}."
                )

                narration = await groq_client.generate(
                    prompt=user_prompt,
                    system_prompt=system_prompt,
                    temperature=0.4,
                    # 150 was cutting the model off mid-sentence before it finished the ~80-word
                    # response the system prompt itself asks for (found via a real "what data is
                    # available" query against a live DHIS2 instance with 5 programs listed).
                    max_tokens=300,
                )
                narration = narration.strip()
            except Exception as exc:
                logger.warning("LLM metadata summary failed, using fallback: %s", exc)
                narration = fallback_narration

        return {
            "success": True,
            "question_type": "list_available",
            "indicators_count": len(indicators),
            "data_elements_count": len(data_elements),
            "org_units_count": len(org_units),
            "programs": summary,
            "narration": narration,
            "row_count": 0,
            "suggestions": [
                "Try specifying a program: 'Show TB data'",
                "Try specifying a period: 'for last quarter'",
                "Use dropdowns for precise selection",
            ],
        }

    async def _handle_vague_question(
        self, connection_id: str, org_id: str, parsed: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Handle vague questions like 'show everything'."""

        # Get default recent indicators
        indicators = await self._cache.get_indicators(connection_id, limit=10)

        if not indicators:
            return {
                "success": False,
                "error": "No indicators are available yet. Your DHIS2 metadata may still be syncing — please try again shortly.",
                "parsed": parsed,
            }

        # Query first few indicators for last 4 quarters (use UIDs)
        dx_codes = [ind.get("uid") for ind in indicators[:5] if ind.get("uid")]

        result = await self._analytics.query_analytics(
            connection_id=connection_id,
            org_id=org_id,
            dx=dx_codes,
            pe=["LAST_4_QUARTERS"],
            ou=["USER_ORGUNIT"],
            skip_meta=False,
            output_id_scheme="NAME",
        )

        if not result.get("success"):
            logger.warning(f"DHIS2 overview query error: {result.get('error')}")
            return {
                "success": False,
                "error": "Could not retrieve overview data. Try asking about a specific program or time period.",
                "parsed": parsed,
            }

        narration = f"Showing overview of {len(dx_codes)} key indicators over the last 4 quarters. "
        narration += f"Found {result.get('height', 0)} data points. "
        narration += "Use the dropdowns to drill down into specific programs or indicators."

        return {
            "success": True,
            "question_type": "overview",
            "dx_codes": dx_codes,
            "indicator_names": [ind.get("display_name", ind.get("code")) for ind in indicators[:5]],
            "pe_codes": ["LAST_4_QUARTERS"],
            "headers": result.get("headers", []),
            "rows": result.get("rows", []),
            "narration": narration,
            "row_count": result.get("height", 0),
            "suggestions": [
                "Specify a program: 'Show TB data'",
                "Specify a period: 'for last month'",
                "Specify a location: 'in Lusaka'",
            ],
        }

    def _generate_suggestions(self, matches: List[Dict]) -> List[str]:
        """Generate follow-up suggestions based on what was found."""
        suggestions = []

        if len(matches) > 5:
            suggestions.append(f"Found {len(matches)} matches. Try being more specific.")

        # Check for program variety
        programs_found = set()
        for m in matches[:5]:
            name = m.get("display_name", "").lower()
            for prog, keywords in PROGRAM_KEYWORDS.items():
                if any(kw in name for kw in keywords):
                    programs_found.add(prog)
                    break

        if len(programs_found) > 1:
            suggestions.append(f"Found data for: {', '.join(programs_found)}. Try focusing on one program.")

        suggestions.extend([
            "Add a time period: 'for last quarter'",
            "Specify a location: 'in Lusaka'",
            "Use dropdowns for precise selection",
        ])

        return suggestions[:3]

    async def _narrate_results(
        self,
        question: str,
        parsed: Dict[str, Any],
        query_result: Dict[str, Any],
        matches: List[Dict],
    ) -> Tuple[str, str]:
        """
        Generate LLM-powered narration from DHIS2 analytics results.

        Returns (narration_text, source) where source is "llm" or "fallback".
        """
        logger.info("[NARRATE_DEBUG] _narrate_results() ENTERED for question: %s", question[:80])
        rows = query_result.get("rows", [])
        height = query_result.get("height", 0)
        metadata = query_result.get("metadata", {})

        if height == 0:
            logger.info("[NARRATE_DEBUG] height=0, returning early with fallback")

            # Provide specific guidance based on what was queried
            helpful_message = "No data found for your query. "

            # Check what dimensions were used
            dx_info = f"{len(matches)} indicator(s)" if matches else "no indicators"
            pe_info = parsed.get("periods", ["LAST_4_QUARTERS"])[0] if parsed.get("periods") else "LAST_4_QUARTERS"
            ou_info = parsed.get("org_unit_level") or parsed.get("org_unit_names") or "your org unit"

            helpful_message += f"I searched for **{dx_info}** "
            helpful_message += f"in **{pe_info}** "
            helpful_message += f"at **{ou_info}**. "

            # Suggest what to try
            suggestions = []
            if not parsed.get("periods"):
                suggestions.append("try specifying a different time period (e.g., 'last year', 'this quarter')")
            if parsed.get("org_unit_level"):
                suggestions.append(f"check if data is reported at level {parsed.get('org_unit_level')} - try a different level")
            if matches:
                suggestions.append("verify these indicators have data for the selected period")
            else:
                suggestions.append("try different search terms or use the dropdown to select indicators")

            if suggestions:
                helpful_message += "\n\n**Try:**\n" + "\n".join(f"• {s}" for s in suggestions[:3])

            return (helpful_message, "fallback")

        # Build structured context for LLM
        context = self._build_narration_context(question, parsed, query_result, matches)
        logger.info("[NARRATE_DEBUG] context built, %d rows, %d matches", len(rows), len(matches))

        # Attempt LLM narration
        try:
            from app.services.groq_client import groq_client
            logger.info("[NARRATE_DEBUG] groq_client imported, api_key set: %s, base_url: %s",
                        bool(groq_client.api_key), groq_client.base_url)

            system_prompt = (
                "You are HIVA, a trusted health intelligence assistant supporting Nigerian "
                "state health administrators and frontline health workers. You are an expert "
                "at interpreting DHIS2 health programme data and translating it into clear, "
                "actionable guidance that helps decision-makers improve health outcomes.\n\n"
                "Your tone is professional, warm, and supportive — like a knowledgeable "
                "colleague who genuinely wants to help. You respect the user's expertise "
                "while making complex data easy to act on.\n\n"
                "When given health data, you:\n"
                "- Lead with a direct, helpful answer to the user's question in one sentence\n"
                "- Highlight 2-3 key findings or patterns, citing specific numbers to build confidence\n"
                "- Gently flag anything that may need attention (e.g. declining coverage, "
                "unusual spikes, equity gaps between facilities or periods)\n"
                "- Close with a practical, respectful recommendation or suggested next step\n"
                "- Use plain, accessible language — no jargon, no raw codes, no column names "
                "like \"dx\", \"pe\", \"ou\"\n"
                "- Format using markdown: **bold** for key numbers, bullet points for "
                "findings, keep it under 233 words\n"
                "- Never mention SQL, APIs, dimensions, or internal system details\n"
                "- Always complete your final sentence. Never end mid-word or mid-sentence. "
                "If you are running low on space, wrap up gracefully rather than trail off."
            )

            import json
            user_prompt = (
                f"Question: {question}\n\n"
                f"Data:\n{json.dumps(context, indent=2, default=str)}"
            )

            logger.info("[NARRATE_DEBUG] calling groq_client.generate(), prompt length: %d chars", len(user_prompt))
            narration = await groq_client.generate(
                prompt=user_prompt,
                system_prompt=system_prompt,
                temperature=0.3,
                max_tokens=600,
            )
            logger.info("[NARRATE_DEBUG] LLM SUCCESS, response length: %d chars, first 100: %s",
                        len(narration), narration[:100])
            return (narration.strip(), "llm")

        except Exception as exc:
            logger.error("[NARRATE_DEBUG] LLM EXCEPTION: type=%s, message=%s", type(exc).__name__, exc, exc_info=True)
            return (self._fallback_narration(parsed, query_result, matches), "fallback")

    def _build_narration_context(
        self,
        question: str,
        parsed: Dict[str, Any],
        query_result: Dict[str, Any],
        matches: List[Dict],
    ) -> Dict[str, Any]:
        """Build a structured context object for the LLM narration prompt."""
        rows = query_result.get("rows", [])
        metadata = query_result.get("metadata", {})
        items = metadata.get("items", {})
        dimensions = metadata.get("dimensions", {})

        # Resolve indicator names
        indicator_names = [m.get("display_name", m.get("code", "Unknown")) for m in matches[:5]]

        # Resolve period labels from metadata items (DHIS2 metaData.items has uid→name mappings)
        pe_dimension = dimensions.get("pe", [])
        period_labels = []
        for pe_id in pe_dimension:
            item = items.get(pe_id, {})
            period_labels.append(item.get("name", pe_id))
        if not period_labels and parsed.get("periods"):
            period_labels = parsed["periods"]

        # Resolve org unit name from metadata
        ou_dimension = dimensions.get("ou", [])
        org_unit_names = []
        for ou_id in ou_dimension:
            item = items.get(ou_id, {})
            org_unit_names.append(item.get("name", ou_id))

        # Extract numeric values for stats
        values: List[float] = []
        for row in rows:
            if len(row) >= 4:
                try:
                    values.append(float(row[3]))
                except (ValueError, IndexError, TypeError):
                    pass

        # Compute stats
        stats: Dict[str, Any] = {}
        if values:
            stats["total"] = round(sum(values), 2)
            stats["average"] = round(sum(values) / len(values), 2)
            stats["min"] = round(min(values), 2)
            stats["max"] = round(max(values), 2)
            stats["data_points"] = len(values)
            if len(values) >= 2:
                stats["trend_direction"] = "increasing" if values[-1] > values[0] else (
                    "decreasing" if values[-1] < values[0] else "stable"
                )

        # Format display rows (limit to 20)
        display_rows = []
        headers = query_result.get("headers", [])
        header_names = [h.get("name", f"col_{i}") for i, h in enumerate(headers)]
        for row in rows[:20]:
            row_dict = {}
            for i, val in enumerate(row):
                col_name = header_names[i] if i < len(header_names) else f"col_{i}"
                # Resolve dimension values to human names where possible
                resolved = items.get(str(val), {}).get("name", val) if items else val
                row_dict[col_name] = resolved
            display_rows.append(row_dict)

        return {
            "indicators": indicator_names,
            "periods": period_labels or ["Not specified"],
            "org_units": org_unit_names or ["User organisation unit"],
            "stats": stats,
            "rows": display_rows,
            "total_rows": len(rows),
        }

    def _fallback_narration(
        self,
        parsed: Dict[str, Any],
        query_result: Dict[str, Any],
        matches: List[Dict],
    ) -> str:
        """Rule-based fallback narration when LLM is unavailable."""
        rows = query_result.get("rows", [])
        height = query_result.get("height", 0)

        values: List[float] = []
        for row in rows:
            if len(row) >= 4:
                try:
                    values.append(float(row[3]))
                except (ValueError, IndexError, TypeError):
                    pass

        parts = []

        indicator_names = [m.get("display_name", m.get("code")) for m in matches[:3]]
        if len(indicator_names) == 1:
            parts.append(f"Queried: {indicator_names[0]}")
        elif len(indicator_names) > 1:
            parts.append(f"Queried {len(indicator_names)} indicators: {', '.join(indicator_names[:2])}...")

        if values:
            total = sum(values)
            avg = total / len(values)
            max_val = max(values)
            min_val = min(values)

            if height == 1:
                parts.append(f"Total: {int(total):,}")
            else:
                parts.append(f"{height} data points. Total: {int(total):,}, Avg: {int(avg):,}, Range: {int(min_val):,} - {int(max_val):,}")

        if parsed.get("periods"):
            parts.append(f"Period: {', '.join(parsed['periods'])}")
        elif parsed.get("is_trend"):
            parts.append("Showing 4-quarter trend")

        if parsed.get("program_filter"):
            parts.append(f"Program: {parsed['program_filter'].upper()}")

        narration = ". ".join(parts) + "."

        if parsed.get("is_trend") and len(values) >= 2:
            trend = self._calculate_trend(values)
            if trend:
                narration += f" Trend: {trend}."

        return narration

    def _calculate_trend(self, values: List[float]) -> Optional[str]:
        """Calculate trend from values."""
        if len(values) < 2:
            return None

        # Simple: compare first half to second half
        mid = len(values) // 2
        first_half = values[:mid]
        second_half = values[mid:]

        if not first_half or not second_half:
            return None

        avg_first = sum(first_half) / len(first_half)
        avg_second = sum(second_half) / len(second_half)

        if avg_second == 0:
            return None

        change = ((avg_second - avg_first) / avg_first) * 100

        if change > 20:
            return f"+{int(change)}% (increasing)"
        elif change > 5:
            return f"+{int(change)}% (slightly increasing)"
        elif change < -20:
            return f"{int(change)}% (decreasing)"
        elif change < -5:
            return f"{int(change)}% (slightly decreasing)"
        else:
            return "stable (no significant change)"


# Singleton
_nl_query_service: Optional[Dhis2NaturalLanguageQuery] = None


def get_dhis2_nl_query() -> Dhis2NaturalLanguageQuery:
    global _nl_query_service
    if _nl_query_service is None:
        _nl_query_service = Dhis2NaturalLanguageQuery()
    return _nl_query_service