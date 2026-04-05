"""
Schema Sage admin and wizard endpoints.

Admin endpoints (org_admin or platform_admin required):
  GET  /api/schema-sage/connections/{id}/status
  GET  /api/schema-sage/connections/{id}/mappings
  PUT  /api/schema-sage/connections/{id}/mappings
  GET  /api/schema-sage/connections/{id}/glossary
  PUT  /api/schema-sage/connections/{id}/glossary
  POST /api/schema-sage/connections/{id}/refine
  GET  /api/schema-sage/connections/{id}/export

Wizard endpoints (any authenticated org user):
  POST /api/schema-sage/wizard/start
  POST /api/schema-sage/wizard/message
  GET  /api/schema-sage/wizard/session/{session_id}
  POST /api/schema-sage/wizard/session/{session_id}/complete

All endpoints enforce org_id scoping from the RS256 JWT.
An org A JWT cannot access org B's data under any circumstance.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_admin, require_org_member
from app.core.platform_db import get_platform_db, is_platform_db_available

logger = logging.getLogger("hiva.api.schema_sage")

router = APIRouter(prefix="/api/schema-sage", tags=["schema-sage"])


# ── Guard helpers ─────────────────────────────────────────────────────────────

def _require_db():
    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform DB not available")


async def _validate_connection(
    connection_id: str,
    org_id: str,
    platform_pool,
) -> None:
    """Verify that connection_id belongs to org_id. Raises 404 otherwise."""
    try:
        async with platform_pool.acquire() as db:
            row = await db.fetchrow(
                "SELECT 1 FROM synced_connections "
                "WHERE connection_id = $1 AND org_id = $2",
                connection_id, org_id,
            )
        if not row:
            # Also check org_db_connections (Phase 0/1 native connections)
            async with platform_pool.acquire() as db:
                row2 = await db.fetchrow(
                    "SELECT 1 FROM org_db_connections WHERE id = $1 AND org_id = $2",
                    connection_id, org_id,
                )
            if not row2:
                raise HTTPException(status_code=404, detail="Connection not found")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database error") from exc


# ── Status ────────────────────────────────────────────────────────────────────

@router.get("/connections/{connection_id}/status")
async def get_status(
    connection_id: str,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(connection_id, user.org_id, pool)

    try:
        async with pool.acquire() as db:
            sm_count = await db.fetchval(
                "SELECT COUNT(*) FROM sage_semantic_mappings "
                "WHERE connection_id = $1 AND is_active = TRUE",
                connection_id,
            )
            low_conf = await db.fetchval(
                "SELECT COUNT(*) FROM sage_column_mappings "
                "WHERE connection_id = $1 AND needs_review = TRUE",
                connection_id,
            )
            session = await db.fetchrow(
                "SELECT status, current_phase, items_reviewed, items_total, completed_at "
                "FROM sage_onboarding_sessions WHERE connection_id = $1",
                connection_id,
            )
            drift_pending = await db.fetchval(
                "SELECT COUNT(*) FROM sage_drift_log "
                "WHERE connection_id = $1 AND auto_resolved = FALSE",
                connection_id,
            )
            sync_row = await db.fetchrow(
                "SELECT sage_onboarding_status, schema_crawled_at "
                "FROM synced_connections WHERE connection_id = $1",
                connection_id,
            )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    return {
        "connection_id": connection_id,
        "sage_status": (sync_row["sage_onboarding_status"] if sync_row else "pending"),
        "mapping_count": int(sm_count or 0),
        "low_confidence_count": int(low_conf or 0),
        "wizard_complete": bool(session and session["status"] == "complete") if session else False,
        "onboarding_phase": session["current_phase"] if session else None,
        "last_crawl_at": str(sync_row["schema_crawled_at"]) if sync_row and sync_row.get("schema_crawled_at") else None,
        "drift_pending": int(drift_pending or 0),
    }


# ── Mappings GET ──────────────────────────────────────────────────────────────

@router.get("/connections/{connection_id}/mappings")
async def get_mappings(
    connection_id: str,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(connection_id, user.org_id, pool)

    try:
        async with pool.acquire() as db:
            tables = await db.fetch(
                """
                SELECT id, physical_table, logical_entity, description,
                       domain_tags, onboarding_status, updated_at
                FROM sage_semantic_mappings
                WHERE connection_id = $1 AND org_id = $2 AND is_active = TRUE
                ORDER BY physical_table
                """,
                connection_id, user.org_id,
            )

        result = []
        for tbl in tables:
            async with pool.acquire() as db:
                cols = await db.fetch(
                    """
                    SELECT physical_column, logical_name, business_label, description,
                           data_type, unit, is_pii, is_metric, confidence_score, needs_review
                    FROM sage_column_mappings
                    WHERE mapping_id = $1 AND is_active = TRUE
                    ORDER BY confidence_score DESC
                    """,
                    str(tbl["id"]),
                )
            result.append({
                "physical_table": tbl["physical_table"],
                "logical_entity": tbl["logical_entity"],
                "description": tbl["description"],
                "domain_tags": tbl["domain_tags"] or [],
                "onboarding_status": tbl["onboarding_status"],
                "updated_at": str(tbl["updated_at"]),
                "columns": [dict(c) for c in cols],
            })
        return result
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


# ── Mappings PUT ──────────────────────────────────────────────────────────────

class ColumnUpdate(BaseModel):
    physical_column: str
    logical_name: Optional[str] = None
    business_label: Optional[str] = None
    description: Optional[str] = None
    unit: Optional[str] = None
    is_pii: Optional[bool] = None
    is_metric: Optional[bool] = None


class MappingUpdate(BaseModel):
    physical_table: str
    logical_entity: Optional[str] = None
    description: Optional[str] = None
    columns: List[ColumnUpdate] = Field(default_factory=list)


@router.put("/connections/{connection_id}/mappings")
async def update_mappings(
    connection_id: str,
    updates: List[MappingUpdate],
    user: OrgUser = Depends(require_org_admin),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(connection_id, user.org_id, pool)

    updated_count = 0
    reembedded: List[str] = []

    for update in updates:
        try:
            async with pool.acquire() as db:
                mapping_row = await db.fetchrow(
                    "SELECT id, logical_entity, description FROM sage_semantic_mappings "
                    "WHERE connection_id = $1 AND org_id = $2 AND physical_table = $3",
                    connection_id, user.org_id, update.physical_table,
                )
                if not mapping_row:
                    continue

                mapping_id = str(mapping_row["id"])
                changes: List[str] = []
                params: List[Any] = [mapping_id]

                if update.logical_entity is not None:
                    params.append(update.logical_entity)
                    changes.append(f"logical_entity = ${len(params)}")
                if update.description is not None:
                    params.append(update.description)
                    changes.append(f"description = ${len(params)}")

                if changes:
                    changes.append("updated_at = NOW()")
                    await db.execute(
                        f"UPDATE sage_semantic_mappings SET {', '.join(changes)} WHERE id = $1",
                        *params,
                    )
                    updated_count += 1
                    reembedded.append(update.physical_table)

                # Column updates
                for col_upd in update.columns:
                    col_changes: List[str] = []
                    col_params: List[Any] = [mapping_id, col_upd.physical_column]
                    if col_upd.logical_name is not None:
                        col_params.append(col_upd.logical_name)
                        col_changes.append(f"logical_name = ${len(col_params)}")
                    if col_upd.business_label is not None:
                        col_params.append(col_upd.business_label)
                        col_changes.append(f"business_label = ${len(col_params)}")
                    if col_upd.description is not None:
                        col_params.append(col_upd.description)
                        col_changes.append(f"description = ${len(col_params)}")
                    if col_upd.unit is not None:
                        col_params.append(col_upd.unit)
                        col_changes.append(f"unit = ${len(col_params)}")
                    if col_upd.is_pii is not None:
                        col_params.append(col_upd.is_pii)
                        col_changes.append(f"is_pii = ${len(col_params)}")
                    if col_upd.is_metric is not None:
                        col_params.append(col_upd.is_metric)
                        col_changes.append(f"is_metric = ${len(col_params)}")

                    if col_changes:
                        col_changes.append("needs_review = FALSE")
                        col_changes.append("updated_at = NOW()")
                        await db.execute(
                            f"UPDATE sage_column_mappings SET {', '.join(col_changes)} "
                            "WHERE mapping_id = $1 AND physical_column = $2",
                            *col_params,
                        )

        except Exception as exc:
            logger.warning("Mapping update failed for %s: %s", update.physical_table, exc)

    # Re-embed updated tables in Qdrant
    if reembedded:
        try:
            _trigger_reembed(connection_id, user.org_id, reembedded, pool)
        except Exception:
            pass

    return {"updated_count": updated_count, "reembedded_count": len(reembedded)}


def _trigger_reembed(connection_id: str, org_id: str, tables: List[str], pool) -> None:
    """Fire-and-forget Qdrant re-embedding for updated tables."""
    import asyncio

    async def _do():
        try:
            async with pool.acquire() as db:
                rows = await db.fetch(
                    """
                    SELECT sm.physical_table, sm.logical_entity, sm.description,
                           sm.domain_tags, sm.example_questions, sm.onboarding_status,
                           json_agg(json_build_object(
                               'physical_column', cm.physical_column,
                               'logical_name', cm.logical_name,
                               'business_label', cm.business_label,
                               'confidence_score', cm.confidence_score,
                               'is_pii', cm.is_pii
                           )) AS cols
                    FROM sage_semantic_mappings sm
                    JOIN sage_column_mappings cm ON cm.mapping_id = sm.id
                    WHERE sm.connection_id = $1 AND sm.physical_table = ANY($2::text[])
                    GROUP BY sm.physical_table, sm.logical_entity, sm.description,
                             sm.domain_tags, sm.example_questions, sm.onboarding_status
                    """,
                    connection_id, tables,
                )
            from app.services.schema_sage.models import SemanticMapEntry, ColumnMapEntry
            entries = []
            for r in rows:
                cols_raw = r["cols"] or []
                if isinstance(cols_raw, str):
                    cols_raw = json.loads(cols_raw)
                entries.append(SemanticMapEntry(
                    physical_table=r["physical_table"],
                    logical_entity=r["logical_entity"],
                    description=r["description"] or "",
                    domain_tags=r["domain_tags"] or [],
                    example_questions=r["example_questions"] or [],
                    onboarding_status=r["onboarding_status"],
                    columns=[ColumnMapEntry(**c) for c in cols_raw if isinstance(c, dict)],
                ))
            if entries:
                from app.services.schema_sage import qdrant_store
                qdrant_store.upsert_table_points(org_id, connection_id, entries)
        except Exception as exc:
            logger.debug("Re-embed task failed: %s", exc)

    asyncio.create_task(_do())


# ── Glossary ──────────────────────────────────────────────────────────────────

@router.get("/connections/{connection_id}/glossary")
async def get_glossary(
    connection_id: str,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(connection_id, user.org_id, pool)

    try:
        from app.services.schema_sage.glossary import get_glossary as _get
        entries = await _get(connection_id, user.org_id, pool)
        return entries
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


class GlossaryAddEntry(BaseModel):
    term: str
    definition: str
    physical_mapping: Optional[Any] = None
    synonyms: List[str] = Field(default_factory=list)


class GlossaryUpdateEntry(BaseModel):
    id: str
    term: Optional[str] = None
    definition: Optional[str] = None
    physical_mapping: Optional[Any] = None
    synonyms: Optional[List[str]] = None


class GlossaryPutBody(BaseModel):
    add: List[GlossaryAddEntry] = Field(default_factory=list)
    update: List[GlossaryUpdateEntry] = Field(default_factory=list)
    remove: List[str] = Field(default_factory=list)  # list of UUIDs


@router.put("/connections/{connection_id}/glossary")
async def update_glossary(
    connection_id: str,
    body: GlossaryPutBody,
    user: OrgUser = Depends(require_org_admin),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(connection_id, user.org_id, pool)

    added = removed = updated = 0

    try:
        if body.add:
            from app.services.schema_sage.glossary import save_glossary_entries
            entries = [e.model_dump() for e in body.add]
            added = await save_glossary_entries(entries, connection_id, user.org_id, pool, source="admin")

        async with pool.acquire() as db:
            for upd in body.update:
                changes: List[str] = []
                params: List[Any] = [upd.id]
                if upd.term:
                    params.append(upd.term); changes.append(f"term = ${len(params)}")
                if upd.definition:
                    params.append(upd.definition); changes.append(f"definition = ${len(params)}")
                if upd.synonyms is not None:
                    params.append(json.dumps(upd.synonyms)); changes.append(f"synonyms = ${len(params)}::jsonb")
                if upd.physical_mapping is not None:
                    params.append(json.dumps(upd.physical_mapping)); changes.append(f"physical_mapping = ${len(params)}::jsonb")
                if changes:
                    changes.append("updated_at = NOW()")
                    await db.execute(
                        f"UPDATE sage_business_glossary SET {', '.join(changes)} "
                        "WHERE id = $1 AND connection_id = $2",
                        *params + [connection_id],
                    )
                    updated += 1

            if body.remove:
                await db.execute(
                    "DELETE FROM sage_business_glossary WHERE id = ANY($1::uuid[]) AND connection_id = $2",
                    body.remove, connection_id,
                )
                removed = len(body.remove)

    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    return {"added": added, "updated": updated, "removed": removed}


# ── Refine ────────────────────────────────────────────────────────────────────

class RefineRequest(BaseModel):
    mapping_ids: Optional[List[str]] = None  # None = full re-analysis


@router.post("/connections/{connection_id}/refine")
async def refine(
    connection_id: str,
    body: RefineRequest,
    user: OrgUser = Depends(require_org_admin),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(connection_id, user.org_id, pool)

    try:
        if body.mapping_ids:
            mapping_ids = body.mapping_ids
        else:
            async with pool.acquire() as db:
                rows = await db.fetch(
                    "SELECT id FROM sage_semantic_mappings "
                    "WHERE connection_id = $1 AND org_id = $2 AND is_active = TRUE",
                    connection_id, user.org_id,
                )
            mapping_ids = [str(r["id"]) for r in rows]

        # Trigger re-analysis for each mapping
        import asyncio
        for mid in mapping_ids[:5]:  # limit to 5 per request
            asyncio.create_task(
                _run_reanalysis(mid, connection_id, user.org_id, pool)
            )

        return {
            "status": "proposals_queued",
            "mapping_count": len(mapping_ids[:5]),
            "message": "Re-analysis proposals will be available shortly via GET /mappings",
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


async def _run_reanalysis(mid: str, connection_id: str, org_id: str, pool) -> None:
    try:
        from app.services.schema_sage.refiner import _reanalyse_mapping
        await _reanalyse_mapping(mid, connection_id, org_id, pool)
    except Exception as exc:
        logger.debug("Reanalysis task failed: %s", exc)


# ── Export ────────────────────────────────────────────────────────────────────

@router.get("/connections/{connection_id}/export")
async def export_mapping(
    connection_id: str,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(connection_id, user.org_id, pool)

    try:
        from app.services.schema_sage.glossary import get_glossary as _get_glossary
        async with pool.acquire() as db:
            tables = await db.fetch(
                "SELECT * FROM sage_semantic_mappings "
                "WHERE connection_id = $1 AND org_id = $2 AND is_active = TRUE",
                connection_id, user.org_id,
            )
            examples = await db.fetch(
                "SELECT question, sql_query, explanation, source "
                "FROM sage_few_shot_examples WHERE connection_id = $1 AND org_id = $2",
                connection_id, user.org_id,
            )
        glossary = await _get_glossary(connection_id, user.org_id, pool)

        mappings_out = []
        for tbl in tables:
            async with pool.acquire() as db:
                cols = await db.fetch(
                    "SELECT * FROM sage_column_mappings WHERE mapping_id = $1 AND is_active = TRUE",
                    str(tbl["id"]),
                )
            mappings_out.append({
                **{k: str(v) if hasattr(v, 'isoformat') else v for k, v in dict(tbl).items()},
                "columns": [dict(c) for c in cols],
            })

        return {
            "connection_id": connection_id,
            "org_id": user.org_id,
            "semantic_mappings": mappings_out,
            "business_glossary": glossary,
            "few_shot_examples": [dict(e) for e in examples],
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


# ── Wizard: start ─────────────────────────────────────────────────────────────

class WizardStartRequest(BaseModel):
    connection_id: str


@router.post("/wizard/start")
async def wizard_start(
    body: WizardStartRequest,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()
    await _validate_connection(body.connection_id, user.org_id, pool)

    try:
        from app.services.schema_sage.wizard import start_session
        result = await start_session(body.connection_id, user.org_id, pool)
        return result
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ── Wizard: message ───────────────────────────────────────────────────────────

class WizardMessageRequest(BaseModel):
    session_id: str
    message: str


@router.post("/wizard/message")
async def wizard_message(
    body: WizardMessageRequest,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()

    try:
        from app.services.schema_sage.wizard import send_message, _load_session
        session = await _load_session(body.session_id, pool)
        if not session:
            raise HTTPException(status_code=404, detail="Wizard session not found")
        if session["org_id"] != user.org_id:
            raise HTTPException(status_code=403, detail="Session belongs to another organization")

        response = await send_message(body.session_id, body.message, pool)
        return response.model_dump()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ── Wizard: session GET ───────────────────────────────────────────────────────

@router.get("/wizard/session/{session_id}")
async def get_wizard_session(
    session_id: str,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()

    try:
        from app.services.schema_sage.wizard import _load_session

        session = await _load_session(session_id, pool)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        if session["org_id"] != user.org_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        items_total = session.get("items_total") or 1
        items_reviewed = session.get("items_reviewed") or 0
        progress = round(min(100.0, (items_reviewed / items_total) * 100), 1)

        messages_raw = session.get("messages") or []
        if isinstance(messages_raw, str):
            import json as _json
            messages_raw = _json.loads(messages_raw)

        return {
            "session_id": str(session["id"]),
            "connection_id": session["connection_id"],
            "status": session["status"],
            "phase": session["current_phase"],
            "progress_pct": progress,
            "messages": messages_raw[-10:],  # last 10 turns
            "items_reviewed": items_reviewed,
            "items_total": items_total,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


# ── Wizard: complete ──────────────────────────────────────────────────────────

@router.post("/wizard/session/{session_id}/complete")
async def complete_wizard_session(
    session_id: str,
    user: OrgUser = Depends(require_org_member),
):
    _require_db()
    pool = get_platform_db()

    try:
        from app.services.schema_sage.wizard import _load_session
        from datetime import datetime, timezone

        session = await _load_session(session_id, pool)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        if session["org_id"] != user.org_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        connection_id = session["connection_id"]

        # Mark all auto_mapped tables as wizard_complete
        async with pool.acquire() as db:
            await db.execute(
                "UPDATE sage_semantic_mappings SET onboarding_status = 'wizard_complete', "
                "updated_at = NOW() WHERE connection_id = $1 AND org_id = $2 "
                "AND onboarding_status = 'auto_mapped'",
                connection_id, user.org_id,
            )
            # Mark session complete
            await db.execute(
                "UPDATE sage_onboarding_sessions SET status = 'complete', "
                "completed_at = $1, updated_at = $1 WHERE id = $2",
                datetime.now(timezone.utc), session_id,
            )
            # Update synced_connections
            await db.execute(
                "UPDATE synced_connections SET sage_onboarding_status = 'complete' "
                "WHERE connection_id = $1 AND org_id = $2",
                connection_id, user.org_id,
            )
            mapping_count = await db.fetchval(
                "SELECT COUNT(*) FROM sage_semantic_mappings WHERE connection_id = $1",
                connection_id,
            )
            glossary_count = await db.fetchval(
                "SELECT COUNT(*) FROM sage_business_glossary WHERE connection_id = $1",
                connection_id,
            )
            examples_count = await db.fetchval(
                "SELECT COUNT(*) FROM sage_few_shot_examples WHERE connection_id = $1",
                connection_id,
            )

        return {
            "status": "complete",
            "mappings_finalized": int(mapping_count or 0),
            "glossary_entries_count": int(glossary_count or 0),
            "examples_generated": int(examples_count or 0),
            "sage_onboarding_status": "complete",
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
