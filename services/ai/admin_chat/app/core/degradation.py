"""
Graceful Degradation Chain - Progressive fallback when components fail.
Level 1: Full pipeline (Groq + analytics + narrative)
Level 2: Cached SQL patterns + template narrative
Level 3: Direct error with helpful message
"""
import logging
import re
from typing import Dict, Any, List, Optional
from app.models.state_models import StateConfig

logger = logging.getLogger("hiva.degradation")


# Pre-computed SQL patterns for common queries when LLM is unavailable
CACHED_PATTERNS = {
    "total_claims": {
        "patterns": [
            r"\btotal\s+claims\b", r"\bhow\s+many\s+claims\b",
            r"\bcount\s+(?:of\s+)?claims\b", r"\bnumber\s+of\s+claims\b",
        ],
        "sql": (
            "SELECT COUNT(DISTINCT c.id) AS total_claims "
            "FROM claims c "
            "JOIN users u ON c.user_id = u.id "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%{db_filter}%'"
        ),
        "narrative": "{state_name} has {total_claims} total claims in the system.",
    },
    "claims_by_status": {
        "patterns": [
            r"\bclaims\s+by\s+status\b", r"\bclaim\s+status\b",
            r"\bstatus\s+breakdown\b",
        ],
        "sql": (
            "SELECT c.status, COUNT(DISTINCT c.id) AS claim_count "
            "FROM claims c "
            "JOIN users u ON c.user_id = u.id "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%{db_filter}%' "
            "GROUP BY c.status"
        ),
        "narrative": "Claims breakdown by status for {state_name}.",
    },
    "provider_count": {
        "patterns": [
            r"\bhow\s+many\s+providers\b", r"\btotal\s+providers\b",
            r"\bnumber\s+of\s+(?:providers|hospitals|facilities)\b",
        ],
        "sql": (
            "SELECT COUNT(DISTINCT p.id) AS total_providers "
            "FROM providers p "
            "JOIN claims c ON c.provider_id = p.id "
            "JOIN users u ON c.user_id = u.id "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%{db_filter}%'"
        ),
        "narrative": "{state_name} has {total_providers} healthcare providers.",
    },
    "enrollee_count": {
        "patterns": [
            r"\bhow\s+many\s+(?:users|enrollees|beneficiaries)\b",
            r"\btotal\s+(?:users|enrollees)\b",
        ],
        "sql": (
            "SELECT COUNT(DISTINCT u.id) AS total_enrollees "
            "FROM users u "
            "JOIN states s ON u.state = s.id "
            "WHERE s.name LIKE '%{db_filter}%'"
        ),
        "narrative": "{state_name} has {total_enrollees} registered enrollees.",
    },
}


class DegradationStrategy:
    """Progressive fallback when pipeline components fail."""

    def find_cached_pattern(
        self, query: str, state: StateConfig
    ) -> Optional[Dict[str, str]]:
        """
        Match query to a cached SQL pattern.
        Returns dict with 'sql' and 'narrative' if found.
        """
        query_lower = query.lower().strip()
        for pattern_name, pattern_def in CACHED_PATTERNS.items():
            for regex in pattern_def["patterns"]:
                if re.search(regex, query_lower, re.IGNORECASE):
                    return {
                        "sql": pattern_def["sql"].format(db_filter=state.db_filter),
                        "narrative_template": pattern_def["narrative"],
                        "pattern_name": pattern_name,
                    }
        return None

    def format_cached_narrative(
        self,
        template: str,
        state: StateConfig,
        results: List[Dict[str, Any]],
    ) -> str:
        """Fill narrative template with actual result values."""
        format_vars = {"state_name": state.name}
        if results:
            for key, val in results[0].items():
                format_vars[key.lower().replace(" ", "_")] = val
        try:
            return template.format(**format_vars)
        except KeyError:
            return f"Query returned {len(results)} results for {state.name}."

    def build_apology_response(self, query: str, state: StateConfig) -> Dict[str, Any]:
        """Level 3: When nothing works, return helpful error."""
        return {
            "success": False,
            "error": (
                f"The analytics service is temporarily degraded. "
                f"Your query for {state.name} could not be processed at this time. "
                f"Please try again in a few minutes, or try a simpler query like "
                f"'total claims' or 'claims by status'."
            ),
            "degradation_level": 3,
            "suggested_queries": [
                "total claims",
                "claims by status",
                "how many providers",
                "how many enrollees",
            ],
        }


# Global instance
degradation_strategy = DegradationStrategy()
