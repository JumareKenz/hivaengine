"""
State-aware narrative intelligence.
Wraps existing insight_generator with state context and Groq-based generation.
"""
from typing import Dict, Any, List, Optional
from app.models.state_models import StateConfig
from app.models.query_models import AnalyticsResult
from app.core.universal_nl2sql import redact_rows_for_llm
from app.services.groq_client import groq_client
from app.services.insight_generator import insight_generator


class StateIntelligence:
    """Generates state-aware narrative insights from query results"""

    SYSTEM_PROMPT = """You are an Executive Healthcare Intelligence Assistant for {state_name} ({region}).

Generate a concise, executive-grade insight from the query results provided.

Rules:
1. Use ONLY the data provided - never invent numbers
2. Reference {state_name} specifically in your response
3. Format: Insight -> Evidence -> Implication
4. Keep response under 200 words
5. Use professional, actionable language
6. If data is empty, state clearly that no data matches the criteria
"""

    async def generate_narrative(
        self,
        query: str,
        results: List[Dict[str, Any]],
        state: StateConfig,
        analytics: Optional[AnalyticsResult] = None,
        sql: Optional[str] = None,
    ) -> str:
        """Generate state-aware narrative from results"""
        # Try Groq-based generation first
        try:
            return await self._generate_groq(query, results, state, analytics)
        except Exception:
            pass

        # Fallback to existing insight_generator
        try:
            return await self._generate_fallback(query, results, sql)
        except Exception:
            return self._generate_basic(query, results, state)

    async def _generate_groq(
        self,
        query: str,
        results: List[Dict[str, Any]],
        state: StateConfig,
        analytics: Optional[AnalyticsResult] = None,
    ) -> str:
        """Generate narrative using Groq"""
        system = self.SYSTEM_PROMPT.format(
            state_name=state.name,
            region=state.region,
        )

        # Build user prompt with results
        results_text = self._format_results(results)
        analytics_text = ""
        if analytics and (analytics.anomalies or analytics.trends):
            parts = []
            for a in analytics.anomalies[:3]:
                parts.append(f"- Anomaly: {a.description}")
            for t in analytics.trends[:3]:
                parts.append(f"- Trend: {t.description}")
            analytics_text = "\n\nAnalytics findings:\n" + "\n".join(parts)

        prompt = f"""Question: {query}

Query Results ({len(results)} rows):
{results_text}
{analytics_text}

Generate an executive insight for {state.name}."""

        return await groq_client.generate(
            prompt=prompt,
            system_prompt=system,
            temperature=0.3,
            max_tokens=500,
        )

    async def _generate_fallback(
        self, query: str, results: List[Dict[str, Any]], sql: Optional[str]
    ) -> str:
        """Fallback to existing insight generator"""
        return await insight_generator.generate_insight(query, results, sql or "")

    def _generate_basic(
        self, query: str, results: List[Dict[str, Any]], state: StateConfig
    ) -> str:
        """Basic template-based narrative when LLM is unavailable"""
        if not results:
            return f"No data found matching your query for {state.name}."

        row_count = len(results)
        if row_count == 1:
            row = results[0]
            values = ", ".join(f"{k}: {v}" for k, v in row.items())
            return f"**{state.name}**: {values}"

        return f"Query returned {row_count} results for {state.name}. Review the data table for details."

    def _format_results(self, results: List[Dict[str, Any]], max_rows: int = 20) -> str:
        """Format results as text for LLM prompt — `redact_rows_for_llm` masks likely-identifying
        column values before they ever reach this prompt (this service has no per-tenant PHI
        classification pipeline; see its own docstring in universal_nl2sql.py for what this
        stopgap does and doesn't cover)."""
        if not results:
            return "No results returned."

        display = redact_rows_for_llm(results[:max_rows])
        lines = []
        for i, row in enumerate(display):
            line = " | ".join(f"{k}: {v}" for k, v in row.items())
            lines.append(f"  {i + 1}. {line}")

        text = "\n".join(lines)
        if len(results) > max_rows:
            text += f"\n  ... and {len(results) - max_rows} more rows"
        return text


# Global instance
state_intelligence = StateIntelligence()
