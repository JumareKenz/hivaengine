"""
State-Aware NL-to-SQL Engine.
Wraps the existing SQL generation pipeline with state context and isolation.
Pipeline: Cache check -> Groq (per-state key) + state context -> SQL -> validation -> rewriter -> isolation guard -> Cache set
"""
import logging
import re
import time
from typing import Dict, Any, Optional
from app.models.state_models import StateConfig
from app.services.groq_client import groq_client
from app.core.state_context import state_context_builder
from app.core.isolation_guard import isolation_guard
from app.services.sql_generator import sql_generator
from app.services.sql_validator import sql_validator
from app.services.sql_rewriter import sql_rewriter

logger = logging.getLogger("hiva.nl_to_sql")


class StateAwareSQLEngine:
    """
    Generates state-isolated SQL from natural language.

    Pipeline:
    1. Check Redis cache for previous identical query+state
    2. Build state-aware prompt context
    3. Generate SQL via per-state Groq client (fallback: shared client)
    4. Run through existing sql_validator
    5. Run through existing sql_rewriter
    6. Enforce isolation guard
    7. Cache the result
    """

    async def generate(
        self,
        query: str,
        state: StateConfig,
        schema_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Generate state-isolated SQL from natural language.

        Returns dict with: sql, isolation_verified, confidence, source, error, execution_time_ms
        """
        start = time.time()
        result = {
            "sql": None,
            "isolation_verified": False,
            "confidence": 0.0,
            "source": "groq_v2",
            "error": None,
            "execution_time_ms": 0,
        }

        try:
            # Step 0: Check Redis cache
            cached = await self._check_cache(query, state.code)
            if cached is not None:
                cached["source"] = f"cache:{cached.get('source', 'groq_v2')}"
                cached["execution_time_ms"] = round((time.time() - start) * 1000, 2)
                logger.info("Cache hit for state=%s query='%s'", state.code, query[:60])
                return cached

            # Step 1: Get schema text
            schema_text = ""
            if schema_info:
                schema_text = sql_generator._format_schema_for_prompt(schema_info, query)
            else:
                try:
                    info = await sql_generator._get_schema_info()
                    schema_text = sql_generator._format_schema_for_prompt(info, query)
                except Exception:
                    schema_text = "Schema not available."

            # Step 2: Build prompts
            system_prompt = state_context_builder.build_system_prompt(state)
            user_prompt = state_context_builder.build_user_prompt(query, state, schema_text)

            # Step 3: Generate SQL via per-state Groq client, fallback to shared
            raw_response = await self._call_groq(
                state.code, user_prompt, system_prompt
            )

            # Extract SQL from response; retry once with a hard directive if LLM gave prose
            sql = self._extract_sql(raw_response)
            if not sql:
                logger.warning(
                    "LLM returned prose for state=%s query='%s'. Retrying with SQL-only directive.",
                    state.code, query[:80],
                )
                retry_prompt = (
                    f"{user_prompt}\n\n"
                    "CRITICAL INSTRUCTION: Your previous response was text, not SQL.\n"
                    "You MUST return ONLY a MySQL SELECT query — no explanations, no prose.\n"
                    "The response must start with the word SELECT and contain nothing else."
                )
                raw_response = await self._call_groq(state.code, retry_prompt, system_prompt)
                sql = self._extract_sql(raw_response)
                if not sql:
                    result["error"] = "Failed to extract SQL from LLM response"
                    return result

            # Step 4: Run through existing validator
            is_valid, rejection = sql_validator.validate(sql, query)
            if not is_valid:
                result["error"] = f"SQL validation failed: {rejection}"
                result["sql"] = sql
                return result

            # Step 5: Run through existing rewriter
            rewritten_sql, was_rewritten, rewrite_error = sql_rewriter.rewrite(sql, query)
            if rewrite_error and not rewritten_sql:
                result["error"] = f"SQL rewrite failed: {rewrite_error}"
                result["sql"] = sql
                return result
            sql = rewritten_sql or sql

            # Step 6: Enforce isolation
            final_sql, verified, iso_error = isolation_guard.enforce(sql, state)
            result["sql"] = final_sql
            result["isolation_verified"] = verified
            if not verified:
                result["error"] = f"Isolation enforcement failed: {iso_error}"
                result["confidence"] = 0.2
            else:
                result["confidence"] = 0.85

            # Step 7: Cache successful result
            if verified and not result["error"]:
                await self._set_cache(query, state.code, result)

        except Exception as e:
            result["error"] = f"SQL generation failed: {str(e)}"

        result["execution_time_ms"] = round((time.time() - start) * 1000, 2)
        return result

    async def _call_groq(
        self, state_code: str, user_prompt: str, system_prompt: str
    ) -> str:
        """
        Try per-state Groq client first, fall back to shared groq_client.
        """
        # Try per-state client
        try:
            from app.core.groq_state_manager import get_state_groq_manager
            manager = get_state_groq_manager()
            if manager is not None and manager.is_initialized:
                client = manager.get_client(state_code)
                return await client.generate(
                    prompt=user_prompt,
                    system_prompt=system_prompt,
                    temperature=0.1,
                    max_tokens=1500,
                )
        except Exception as e:
            logger.warning(
                "Per-state Groq client failed for '%s', falling back to shared: %s",
                state_code, e,
            )

        # Fallback to shared client
        return await groq_client.generate(
            prompt=user_prompt,
            system_prompt=system_prompt,
            temperature=0.1,
            max_tokens=1500,
        )

    async def _check_cache(self, query: str, state_code: str) -> Optional[Dict[str, Any]]:
        """Check Redis cache. Returns None on miss or if cache unavailable."""
        try:
            from app.core.redis_cache import get_query_cache
            cache = get_query_cache()
            if cache is not None and cache.is_available:
                return await cache.get(query, state_code)
        except Exception as e:
            logger.debug("Cache check failed: %s", e)
        return None

    async def _set_cache(self, query: str, state_code: str, result: Dict[str, Any]):
        """Cache a successful result. Silent on failure."""
        try:
            from app.core.redis_cache import get_query_cache
            cache = get_query_cache()
            if cache is not None and cache.is_available:
                await cache.set(query, state_code, result, query_type="aggregate")
        except Exception as e:
            logger.debug("Cache set failed: %s", e)

    def _extract_sql(self, response: str) -> Optional[str]:
        """Extract SQL query from LLM response text"""
        if not response:
            return None

        # Try to extract from ```sql ... ``` block
        sql_block = re.search(r'```(?:sql)?\s*\n?(.*?)\n?```', response, re.DOTALL | re.IGNORECASE)
        if sql_block:
            return sql_block.group(1).strip()

        # Try to find SELECT statement directly
        select_match = re.search(r'(SELECT\s+.+?)(?:;|\Z)', response, re.DOTALL | re.IGNORECASE)
        if select_match:
            return select_match.group(1).strip().rstrip(';')

        # Return full response if it looks like SQL
        cleaned = response.strip()
        if cleaned.upper().startswith('SELECT'):
            return cleaned.rstrip(';')

        return None


# Global instance
state_sql_engine = StateAwareSQLEngine()
