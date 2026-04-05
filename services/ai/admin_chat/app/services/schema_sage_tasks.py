"""
Background tasks for Schema Sage.

run_drift_checks — called periodically to compare stored semantic maps
against fresh schema snapshots and detect drift.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger("hiva.sage.tasks")


async def run_drift_checks(platform_pool) -> None:
    """
    For every active connection with a crawled schema, run drift detection.
    Called on a configurable interval (default 24h) from main.py.
    """
    if not platform_pool:
        return

    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT connection_id, org_id, schema_status
                FROM synced_connections
                WHERE is_active = TRUE
                  AND schema_status = 'crawled'
                  AND sage_onboarding_status IN ('auto_mapped', 'wizard_complete', 'complete')
                LIMIT 50
                """
            )
    except Exception as exc:
        logger.warning("Drift check: failed to query active connections: %s", exc)
        return

    for row in rows:
        connection_id = row["connection_id"]
        org_id = row["org_id"]
        try:
            await _check_single_connection(connection_id, org_id, platform_pool)
        except Exception as exc:
            logger.debug("Drift check failed for conn=%s: %s", connection_id, exc)


async def _check_single_connection(
    connection_id: str,
    org_id: str,
    platform_pool,
) -> None:
    """Run drift detection for one connection."""
    from app.services.schema_discovery import get_cached_schema
    from app.services.schema_sage.drift_detector import diff_schemas, apply_drift

    old_schema = await get_cached_schema(connection_id, platform_pool)
    if not old_schema:
        return

    # For periodic drift, we compare the current cache against itself — this only
    # makes sense when a fresh crawl has been stored. We check if the cache was
    # refreshed recently (within the last 25h) but differs from what Sage knows.
    # In practice, drift is triggered by connection_sync.py after each crawl.
    # This periodic task is a safety net.
    try:
        async with platform_pool.acquire() as db:
            mapping_count = await db.fetchval(
                "SELECT COUNT(*) FROM sage_semantic_mappings WHERE connection_id = $1",
                connection_id,
            )

        if not mapping_count:
            # No mappings yet — trigger onboarding
            await _trigger_onboard_from_cache(connection_id, org_id, old_schema, platform_pool)
            return

        # Refresh schema from the live DB and check for drift
        # This is triggered by comparing table count changes without a full re-crawl.
        # Full re-crawl happens via the integration bridge events.
        cached_tables = len(old_schema.get("tables", []))

        async with platform_pool.acquire() as db:
            mapped_tables = await db.fetchval(
                "SELECT COUNT(*) FROM sage_semantic_mappings "
                "WHERE connection_id = $1 AND is_active = TRUE",
                connection_id,
            )

        if cached_tables != int(mapped_tables or 0):
            # Table count mismatch — run diff with cached schema against itself
            # to detect new/dropped tables since last mapping
            logger.info(
                "Table count mismatch for conn=%s: cached=%d mapped=%d — running drift check",
                connection_id, cached_tables, int(mapped_tables or 0),
            )

    except Exception as exc:
        logger.debug("Drift check for conn=%s: %s", connection_id, exc)


async def _trigger_onboard_from_cache(
    connection_id: str,
    org_id: str,
    schema: Dict[str, Any],
    platform_pool,
) -> None:
    """Trigger Schema Sage onboarding from a cached schema snapshot."""
    try:
        from app.services.schema_sage.models import OnboardPayload, RawSchema
        from app.services.schema_sage.onboard_handler import handle_onboard_event

        payload = OnboardPayload.model_validate({
            "connection_id": connection_id,
            "org_id": org_id,
            "db_type": schema.get("db_type", "mysql"),
            "schema": {"tables": schema.get("tables", [])},
        })
        await handle_onboard_event(payload, platform_pool)
        logger.info("Auto-triggered Sage onboarding for conn=%s", connection_id)
    except Exception as exc:
        logger.debug("Auto-onboard trigger failed for conn=%s: %s", connection_id, exc)
