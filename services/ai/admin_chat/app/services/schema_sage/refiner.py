"""
Self-Refinement Engine — confidence scoring + automatic re-analysis trigger.

On each query result:
  success → confidence EMA nudges up
  failure → confidence EMA nudges down
After 3 consecutive failures on same mapping set → trigger Groq re-analysis.
Re-analysis proposals are stored pending admin approval.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.sage.refiner")

_EMA_ALPHA = 0.10   # weight of the new observation
_REANALYSIS_THRESHOLD = 3   # consecutive failures before re-analysis


async def record_feedback(
    connection_id: str,
    org_id: str,
    mapping_ids: List[str],
    was_successful: bool,
    query_id: Optional[str],
    failure_type: Optional[str],
    failure_detail: Optional[str],
    platform_pool,
) -> None:
    """
    Record query outcome in sage_refinement_log and update confidence scores.
    Triggers re-analysis if consecutive failure threshold is reached.
    """
    if not platform_pool or not mapping_ids:
        return

    now = datetime.now(timezone.utc)

    try:
        async with platform_pool.acquire() as db:
            # Insert refinement log entry
            await db.execute(
                """
                INSERT INTO sage_refinement_log
                    (id, connection_id, org_id, mapping_ids, query_id,
                     was_successful, failure_type, failure_detail, recorded_at)
                VALUES ($1,$2,$3,$4::jsonb,$5,$6,$7,$8,$9)
                """,
                str(uuid.uuid4()), connection_id, org_id,
                json.dumps(mapping_ids), query_id,
                was_successful, failure_type, failure_detail, now,
            )

            # Update EMA confidence for each affected column mapping
            delta = _EMA_ALPHA if was_successful else -_EMA_ALPHA
            # We don't have individual column IDs here, just mapping (table) IDs.
            # Update all columns for those table mappings.
            for mapping_id in mapping_ids:
                await db.execute(
                    """
                    UPDATE sage_column_mappings
                    SET confidence_score = GREATEST(0.0, LEAST(1.0, confidence_score + $1)),
                        updated_at = NOW()
                    WHERE mapping_id = $2
                    """,
                    delta, mapping_id,
                )

            if not was_successful:
                # Count consecutive failures for these mappings
                for mapping_id in mapping_ids:
                    consec = await db.fetchval(
                        """
                        SELECT COUNT(*) FROM (
                            SELECT was_successful
                            FROM sage_refinement_log
                            WHERE connection_id = $1
                              AND mapping_ids::text LIKE $2
                            ORDER BY recorded_at DESC
                            LIMIT $3
                        ) recent
                        WHERE was_successful = FALSE
                        """,
                        connection_id,
                        f"%{mapping_id}%",
                        _REANALYSIS_THRESHOLD,
                    )
                    if consec and int(consec) >= _REANALYSIS_THRESHOLD:
                        logger.info(
                            "Reanalysis threshold reached for mapping %s — queuing re-analysis",
                            mapping_id,
                        )
                        # Queue re-analysis as a background task
                        import asyncio
                        asyncio.create_task(
                            _reanalyse_mapping(mapping_id, connection_id, org_id, platform_pool)
                        )
                        break  # One re-analysis per feedback event is enough

    except Exception as exc:
        logger.debug("record_feedback failed: %s", exc)


async def _reanalyse_mapping(
    mapping_id: str,
    connection_id: str,
    org_id: str,
    platform_pool,
) -> None:
    """
    Re-analyse a specific table mapping using Groq.
    Stores proposals in a pending state for admin review.
    """
    from app.services.groq_client import groq_client

    try:
        async with platform_pool.acquire() as db:
            # Load current mapping
            sm = await db.fetchrow(
                "SELECT physical_table, logical_entity, description FROM sage_semantic_mappings "
                "WHERE id = $1 AND connection_id = $2",
                mapping_id, connection_id,
            )
            if not sm:
                return

            # Load recent failures
            failures = await db.fetch(
                """
                SELECT failure_type, failure_detail, recorded_at
                FROM sage_refinement_log
                WHERE connection_id = $1 AND mapping_ids::text LIKE $2
                  AND was_successful = FALSE
                ORDER BY recorded_at DESC LIMIT 5
                """,
                connection_id, f"%{mapping_id}%",
            )

            # Load column mappings
            cols = await db.fetch(
                "SELECT physical_column, logical_name, business_label, data_type, confidence_score "
                "FROM sage_column_mappings WHERE mapping_id = $1",
                mapping_id,
            )

        if not cols:
            return

        failure_desc = "\n".join(
            f"- {f['failure_type']}: {f['failure_detail']}"
            for f in failures
        ) or "Unknown failures"

        col_desc = "\n".join(
            f"  {c['physical_column']} ({c['data_type']}) → currently '{c['logical_name']}' "
            f"[confidence: {c['confidence_score']:.2f}]"
            for c in cols
        )

        prompt = (
            f"A database table called '{sm['physical_table']}' (currently labelled "
            f"'{sm['logical_entity']}') has produced {len(failures)} consecutive failed queries.\n\n"
            f"Current column mappings:\n{col_desc}\n\n"
            f"Recent failures:\n{failure_desc}\n\n"
            "Re-analyse this table. What corrections to the semantic mappings might fix these failures?\n"
            "Return JSON: {\"table_label\": \"...\", \"table_description\": \"...\", "
            "\"column_corrections\": [{\"physical_column\": \"...\", \"suggested_label\": \"...\", "
            "\"suggested_description\": \"...\", \"reason\": \"...\"}]}\n"
            "Return ONLY the JSON."
        )

        raw = await groq_client.generate(
            prompt=prompt,
            system_prompt="You are a database schema analyst. Propose mapping corrections based on failure evidence.",
            temperature=0.1,
            max_tokens=1000,
        )

        clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
        proposals = json.loads(clean)

        # Store proposals as pending in the mapping metadata (extra_options field approach)
        # We store proposals in a simple JSON column appended to the description for now
        proposal_note = f"\n\n[REANALYSIS_PROPOSAL:{json.dumps(proposals)}]"
        async with platform_pool.acquire() as db:
            await db.execute(
                "UPDATE sage_semantic_mappings SET description = description || $1, "
                "updated_at = NOW() WHERE id = $2",
                proposal_note, mapping_id,
            )

        logger.info("Re-analysis proposal stored for mapping %s", mapping_id)

    except Exception as exc:
        logger.debug("Re-analysis failed for mapping %s: %s", mapping_id, exc)


def classify_failure_type(error: Optional[str]) -> Optional[str]:
    """Classify a SQL error string into a failure_type category."""
    if not error:
        return None
    err_lower = error.lower()
    if "table" in err_lower and ("not exist" in err_lower or "doesn't exist" in err_lower):
        return "wrong_table"
    if "column" in err_lower and ("not exist" in err_lower or "unknown" in err_lower):
        return "wrong_column"
    if "timeout" in err_lower or "too long" in err_lower:
        return "timeout"
    if "permission" in err_lower or "denied" in err_lower:
        return "permission"
    if "syntax" in err_lower or "parse" in err_lower:
        return "sql_syntax"
    if "no results" in err_lower or "empty" in err_lower:
        return "no_results"
    return "sql_error"
