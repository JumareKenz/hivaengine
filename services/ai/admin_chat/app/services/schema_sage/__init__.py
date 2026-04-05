"""
Schema Sage — public API surface.

Every function in this module is designed to be called from org_sql_pipeline.py
inside a try/except block.  If any import or execution fails, the pipeline
falls back to raw schema mode gracefully.

Usage from org_sql_pipeline.py:
    from app.services.schema_sage import get_sage_context, rewrite_sql, record_feedback
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.sage")


async def get_sage_context(
    connection_id: str,
    org_id: str,
    query: str,
    platform_pool=None,
    raw_schema: Optional[Dict[str, Any]] = None,
    top_k: int = 10,
) -> Dict[str, Any]:
    """
    Retrieve semantic context for a query.

    Returns a dict with keys: relevant_tables, glossary_entries,
    few_shot_examples, sage_confidence, fallback_mode, used_mapping_ids.

    Never raises — returns fallback_mode=True on any error.
    """
    try:
        if platform_pool is None:
            from app.core.platform_db import get_platform_db
            platform_pool = get_platform_db()
    except Exception:
        return {"fallback_mode": True, "sage_confidence": 0.0, "used_mapping_ids": []}

    try:
        from app.services.schema_sage.retrieval import get_context
        ctx = await get_context(
            connection_id=connection_id,
            org_id=org_id,
            query=query,
            platform_pool=platform_pool,
            raw_schema=raw_schema,
            top_k=top_k,
        )
        return ctx.model_dump()
    except Exception as exc:
        logger.info("Schema Sage context retrieval failed: %s", type(exc).__name__)
        return {"fallback_mode": True, "sage_confidence": 0.0, "used_mapping_ids": []}


async def rewrite_sql(
    failed_sql: str,
    error_message: str,
    original_query: str,
    connection_id: str,
    org_id: str,
    mapping_ids_used: Optional[List[str]] = None,
    platform_pool=None,
) -> Dict[str, Any]:
    """
    Attempt to rewrite a failed SQL query.

    Returns dict with keys: success, rewritten_sql, explanation,
    clarification_needed, attempt_detail.

    Never raises.
    """
    try:
        if platform_pool is None:
            from app.core.platform_db import get_platform_db
            platform_pool = get_platform_db()
    except Exception:
        return {"success": False, "attempt_detail": "platform db unavailable"}

    try:
        from app.services.schema_sage.rewrite_engine import rewrite
        result = await rewrite(
            failed_sql=failed_sql,
            error_message=error_message,
            original_query=original_query,
            mapping_ids_used=mapping_ids_used or [],
            connection_id=connection_id,
            org_id=org_id,
            platform_pool=platform_pool,
        )
        return result.model_dump()
    except Exception as exc:
        logger.info("Schema Sage rewrite failed: %s", type(exc).__name__)
        return {"success": False, "attempt_detail": str(exc)}


async def record_feedback(
    connection_id: str,
    org_id: str,
    was_successful: bool,
    query_id: Optional[str] = None,
    mapping_ids: Optional[List[str]] = None,
    failure_type: Optional[str] = None,
    failure_detail: Optional[str] = None,
    platform_pool=None,
) -> None:
    """
    Record query outcome for self-refinement.
    Fire-and-forget — never raises, never blocks.
    """
    try:
        if platform_pool is None:
            from app.core.platform_db import get_platform_db
            platform_pool = get_platform_db()
        from app.services.schema_sage.refiner import record_feedback as _record
        await _record(
            connection_id=connection_id,
            org_id=org_id,
            mapping_ids=mapping_ids or [],
            was_successful=was_successful,
            query_id=query_id,
            failure_type=failure_type,
            failure_detail=failure_detail,
            platform_pool=platform_pool,
        )
    except Exception as exc:
        logger.debug("Schema Sage feedback record failed: %s", exc)


def build_sage_prompt(context: Dict[str, Any], raw_ddl: str, intent: str = "other") -> Optional[str]:
    """
    Build an enriched NL-to-SQL system prompt.
    Returns None if context is in fallback_mode.
    Never raises.
    """
    if context.get("fallback_mode", True):
        return None
    try:
        from app.services.schema_sage.models import SageContext
        from app.services.schema_sage.retrieval import build_sage_system_prompt
        ctx = SageContext(**context)
        return build_sage_system_prompt(ctx, raw_ddl, intent)
    except Exception as exc:
        logger.debug("Sage prompt build failed: %s", exc)
        return None
