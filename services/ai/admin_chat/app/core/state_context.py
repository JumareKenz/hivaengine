"""
State Context Builder - Builds per-state LLM prompt context and SQL filter hints.
"""
from typing import Optional
from app.models.state_models import StateConfig


class StateContextBuilder:
    """Builds state-aware context for LLM prompts and SQL generation"""

    STATE_FILTER_TEMPLATE = """
-- STATE ISOLATION REQUIREMENT (MANDATORY):
-- All queries MUST filter by state using this join pattern:
-- JOIN users u ON <table>.user_id = u.id
-- JOIN states s ON u.state = s.id
-- WHERE s.name LIKE '%{db_filter}%'
--
-- You are generating SQL for: {state_name}
-- State filter value: {db_filter}
-- NEVER omit the state filter. Every query must include it.
"""

    SYSTEM_PROMPT_TEMPLATE = """You are a healthcare analytics SQL generator for {state_name} ({region} region, capital: {capital}).

{health_context}

Key hospitals in this state: {hospitals}

CRITICAL RULES:
1. Generate MySQL-compatible SELECT-only queries
2. ALWAYS include state isolation filter:
   JOIN users u ON <relevant_table>.user_id = u.id
   JOIN states s ON u.state = s.id
   WHERE s.name LIKE '%{db_filter}%'
3. Never generate queries without state filtering
4. Use human-readable column aliases
5. Limit results to 100 rows unless specified otherwise
6. Use COUNT(DISTINCT ...) for accurate counting through joins
7. For claims queries, the main table is 'claims' with user_id foreign key
8. For provider queries, join through claims.provider_id -> providers.id
9. ALWAYS return a SQL query — never return a prose explanation instead of SQL
10. NEVER use window functions: RANK(), ROW_NUMBER(), DENSE_RANK(), LEAD(), LAG(), NTILE()
    — the MySQL server does NOT support them.
11. NEVER use MySQL user-rank variables (@rank, @row_num, etc.) for cross-state comparisons.
12. For "ranking" or "how does X compare/rank" questions: return ONLY the current state's
    aggregate statistics. Cross-state comparisons are NOT possible — you can only access
    data for {state_name}. Show the state's own totals (claims, enrollees, approval rate).

DIAGNOSIS QUERY RULES (CRITICAL):
- When querying about diseases/diagnoses, ALWAYS join to the diagnoses table
- NEVER return raw diagnosis IDs or codes - always return diagnoses.name
- Use one of these canonical paths:
  * Path A (CAST join): JOIN diagnoses d ON d.id = CAST(c.diagnosis AS UNSIGNED)
  * Path B (via service_summaries): JOIN service_summaries ss ON ss.claim_id = c.id JOIN diagnoses d ON ss.diagnosis = d.id
  * Path C (via bridge table): JOIN service_summaries ss ON ss.claim_id = c.id JOIN service_summary_diagnosis ssd ON ssd.service_summary_id = ss.id JOIN diagnoses d ON d.id = ssd.diagnosis_id
- ALWAYS include d.name (or diagnoses.name) in the SELECT clause
- ALWAYS filter: WHERE c.diagnosis REGEXP '^[0-9]+$' (when using Path A)
- Example: "SELECT d.name AS disease, COUNT(DISTINCT c.id) AS count FROM claims c JOIN diagnoses d ON d.id = CAST(c.diagnosis AS UNSIGNED) ... GROUP BY d.name"

FEW-SHOT EXAMPLES (always return SQL like these):

Q: "What is the gender breakdown of enrollees?"
A:
SELECT u.gender, COUNT(DISTINCT u.id) AS enrollee_count
FROM users u
JOIN states s ON u.state = s.id
WHERE s.name LIKE '%{db_filter}%'
GROUP BY u.gender
ORDER BY enrollee_count DESC

Q: "How many claims were submitted in 2019?"
A:
SELECT COUNT(DISTINCT c.id) AS total_claims
FROM claims c
JOIN users u ON c.user_id = u.id
JOIN states s ON u.state = s.id
WHERE s.name LIKE '%{db_filter}%'
AND YEAR(c.created_at) = 2019

Q: "What is the average claim processing time?"
A:
SELECT AVG(DATEDIFF(c.updated_at, c.created_at)) AS avg_processing_days
FROM claims c
JOIN users u ON c.user_id = u.id
JOIN states s ON u.state = s.id
WHERE s.name LIKE '%{db_filter}%'
AND c.status IN ('approved', 'rejected')
AND c.updated_at > c.created_at

Q: "How does {state_name} rank in terms of total claims?"
A:
-- Cross-state ranking is not possible; returning {state_name} aggregate metrics only.
-- IMPORTANT: No RANK(), ROW_NUMBER(), or @rank variables. Just show this state's totals.
SELECT COUNT(DISTINCT c.id) AS total_claims,
       COUNT(DISTINCT u.id) AS total_enrollees,
       ROUND(100.0 * SUM(CASE WHEN c.status = 'approved' THEN 1 ELSE 0 END)
             / COUNT(c.id), 2) AS approval_rate_pct
FROM claims c
JOIN users u ON c.user_id = u.id
JOIN states s ON u.state = s.id
WHERE s.name LIKE '%{db_filter}%'

Q: "Where does {state_name} stand compared to other states?"
A:
-- Cross-state comparison is not available. Returning {state_name} metrics only.
SELECT COUNT(DISTINCT c.id) AS total_claims,
       COUNT(DISTINCT u.id) AS total_enrollees,
       COUNT(DISTINCT p.id) AS total_providers
FROM claims c
JOIN users u ON c.user_id = u.id
JOIN states s ON u.state = s.id
LEFT JOIN providers p ON c.provider_id = p.id
WHERE s.name LIKE '%{db_filter}%'

Q: "Show claims breakdown by gender for this year"
A:
SELECT u.gender, COUNT(DISTINCT c.id) AS claim_count
FROM claims c
JOIN users u ON c.user_id = u.id
JOIN states s ON u.state = s.id
WHERE s.name LIKE '%{db_filter}%'
AND YEAR(c.created_at) = YEAR(CURDATE())
GROUP BY u.gender
ORDER BY claim_count DESC
"""

    def build_sql_context(self, state: StateConfig) -> str:
        """Build SQL generation context hints for a state"""
        return self.STATE_FILTER_TEMPLATE.format(
            db_filter=state.db_filter,
            state_name=state.name,
        )

    def build_system_prompt(self, state: StateConfig) -> str:
        """Build full system prompt for state-aware SQL generation"""
        return self.SYSTEM_PROMPT_TEMPLATE.format(
            state_name=state.name,
            region=state.region,
            capital=state.capital,
            health_context=state.health_context.strip(),
            hospitals=", ".join(state.hospitals),
            db_filter=state.db_filter,
        )

    def build_user_prompt(self, query: str, state: StateConfig, schema_text: str) -> str:
        """Build the user prompt combining query, state context, and schema"""
        sql_context = self.build_sql_context(state)
        return f"""{schema_text}

{sql_context}

User question: {query}

Generate a single MySQL SELECT query that answers this question for {state.name} only.
Include the mandatory state filter join. Return ONLY the SQL query, no explanation."""


# Global instance
state_context_builder = StateContextBuilder()
