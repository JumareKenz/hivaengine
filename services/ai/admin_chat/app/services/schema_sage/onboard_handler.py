"""
Onboarding handler — entry point for POST /internal/schema-sage/onboard.

Receives a raw crawled schema from the integration bridge, runs auto-mapping,
persists results to PostgreSQL, and initialises the Qdrant collection.
All work is done in an async task so the endpoint returns immediately.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from app.services.schema_sage.models import OnboardPayload, OnboardResult
from app.services.schema_sage.mapping_engine import auto_map_schema, persist_mappings
from app.services.schema_sage import qdrant_store

logger = logging.getLogger("hiva.sage.onboard")


async def _do_onboard(payload: OnboardPayload, platform_pool) -> None:
    """
    Heavy async work: auto-map + persist + embed.
    Runs as a background task — errors are caught and logged, never propagated.
    """
    connection_id = payload.connection_id
    org_id = payload.org_id

    try:
        # 1. Ensure Qdrant collection exists for this org
        try:
            qdrant_store.ensure_collection(org_id)
        except Exception as exc:
            logger.warning("Qdrant collection init failed for org %s: %s", org_id, exc)

        # 2. Auto-map schema using Groq
        entries, low_confidence_count = await auto_map_schema(payload, platform_pool)
        if not entries:
            logger.warning("No mappings generated for conn_id=%s", connection_id)
            return

        # 3. Persist to PostgreSQL
        mapping_ids = await persist_mappings(entries, connection_id, org_id, platform_pool)

        # 4. Embed and upsert into Qdrant
        try:
            qdrant_store.upsert_table_points(org_id, connection_id, entries)
        except Exception as exc:
            logger.warning("Qdrant upsert failed for conn=%s: %s", connection_id, exc)

        # 5. Update synced_connections sage_onboarding_status
        wizard_required = any(
            any(c.needs_review for c in e.columns)
            for e in entries
        )
        new_status = "auto_mapped" if wizard_required else "auto_complete"
        try:
            async with platform_pool.acquire() as db:
                await db.execute(
                    "UPDATE synced_connections SET sage_onboarding_status = $1 "
                    "WHERE connection_id = $2",
                    new_status, connection_id,
                )
        except Exception as exc:
            logger.debug("synced_connections sage status update failed: %s", exc)

        logger.info(
            "Schema Sage onboarding complete: conn=%s mappings=%d low_conf=%d wizard_required=%s",
            connection_id, len(entries), low_confidence_count, wizard_required,
        )

    except Exception as exc:
        logger.error("Schema Sage onboarding failed for conn=%s: %s", connection_id, exc)
        try:
            async with platform_pool.acquire() as db:
                await db.execute(
                    "UPDATE synced_connections SET sage_onboarding_status = 'failed' "
                    "WHERE connection_id = $1",
                    connection_id,
                )
        except Exception:
            pass


async def handle_onboard_event(
    payload: OnboardPayload,
    platform_pool,
) -> OnboardResult:
    """
    Synchronous part of onboarding: quick count of tables and dispatch async task.
    Returns immediately with a preliminary result.
    """
    table_count = len(payload.raw_schema.tables) if payload.raw_schema else 0

    # Fire-and-forget the heavy work
    asyncio.create_task(_do_onboard(payload, platform_pool))

    return OnboardResult(
        status="accepted",
        connection_id=payload.connection_id,
        mapping_count=table_count,
        low_confidence_count=0,   # updated asynchronously
        onboarding_status="auto_mapping",
        wizard_required=True,     # conservative default until mapping completes
    )
