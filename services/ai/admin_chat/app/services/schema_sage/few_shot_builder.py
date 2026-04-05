"""
Few-shot example generator — creates org-specific NL-to-SQL pairs using
the validated semantic map and org context summary.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.sage.fewshot")

_TARGET_COUNT = 12


async def generate_examples(
    context_summary: str,
    semantic_map: List[Dict[str, Any]],
    connection_id: str,
    org_id: str,
    db_type: str,
    platform_pool,
    target_count: int = _TARGET_COUNT,
) -> List[Dict[str, Any]]:
    """
    Generate NL-to-SQL few-shot examples using Groq.
    Stores valid examples in sage_few_shot_examples and Qdrant.
    Returns list of {question, sql, explanation} dicts.
    """
    from app.services.groq_client import groq_client

    if not semantic_map:
        return []

    # Build a compact schema description for the prompt
    schema_desc_parts: List[str] = []
    for entry in semantic_map[:10]:  # cap at 10 tables
        tbl_line = f"{entry.get('physical_table')} ('{entry.get('logical_entity')}')"
        col_parts = []
        for col in (entry.get("columns") or [])[:8]:  # cap at 8 cols
            if not col.get("is_pii"):
                col_parts.append(f"{col.get('physical_column')} '{col.get('business_label')}'")
        if col_parts:
            tbl_line += ": " + ", ".join(col_parts)
        schema_desc_parts.append(tbl_line)

    schema_desc = "\n".join(schema_desc_parts)

    prompt = (
        f"Organization: {context_summary}\n"
        f"Database type: {db_type}\n\n"
        f"Schema:\n{schema_desc}\n\n"
        f"Generate exactly {target_count} natural language question → SQL query pairs "
        f"that this organization would actually ask from their data.\n"
        f"Cover: counts, aggregations, date filters, rankings, trend analysis, comparisons.\n"
        f"Each SQL must be a single SELECT using the actual physical column/table names.\n"
        f"No LIMIT clause.\n\n"
        f'Return ONLY a JSON array. Each element: {{"question": "...", "sql": "...", "explanation": "..."}}'
    )

    try:
        raw = await groq_client.generate(
            prompt=prompt,
            system_prompt=(
                "You generate NL-to-SQL training examples. "
                "Return only a valid JSON array of objects with question, sql, explanation."
            ),
            temperature=0.3,
            max_tokens=3000,
        )
    except Exception as exc:
        logger.warning("Few-shot generation failed: %s", exc)
        return []

    clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()
    if clean.startswith("{"):
        clean = f"[{clean}]"

    try:
        examples: List[Dict[str, Any]] = json.loads(clean)
    except Exception as exc:
        logger.warning("Few-shot JSON parse failed: %s — raw: %.200s", exc, clean)
        return []

    if not isinstance(examples, list):
        return []

    # Persist and embed valid examples
    await _persist_examples(examples, connection_id, org_id, platform_pool)

    return examples[:target_count]


async def _persist_examples(
    examples: List[Dict[str, Any]],
    connection_id: str,
    org_id: str,
    platform_pool,
) -> None:
    """Store examples in PostgreSQL and Qdrant."""
    now = datetime.now(timezone.utc)
    saved_for_qdrant: List[Dict[str, Any]] = []

    if platform_pool:
        async with platform_pool.acquire() as db:
            for ex in examples:
                question = ex.get("question", "").strip()
                sql = ex.get("sql", "").strip()
                if not question or not sql:
                    continue
                ex_id = str(uuid.uuid4())
                try:
                    await db.execute(
                        """
                        INSERT INTO sage_few_shot_examples
                            (id, connection_id, org_id, question, sql_query, explanation,
                             source, created_at, updated_at)
                        VALUES ($1,$2,$3,$4,$5,$6,'wizard',$7,$7)
                        ON CONFLICT DO NOTHING
                        """,
                        ex_id, connection_id, org_id,
                        question, sql, ex.get("explanation", ""), now,
                    )
                    saved_for_qdrant.append({"question": question, "sql": sql,
                                             "explanation": ex.get("explanation", "")})
                except Exception as exc:
                    logger.debug("Example persist failed: %s", exc)

    # Embed into Qdrant
    if saved_for_qdrant:
        try:
            from app.services.schema_sage import qdrant_store
            qdrant_store.upsert_example_points(org_id, connection_id, saved_for_qdrant)
        except Exception as exc:
            logger.debug("Example Qdrant upsert failed: %s", exc)
