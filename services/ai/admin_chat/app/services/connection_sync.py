"""
Connection sync service — handles events from Port 8400 and drives schema crawl.

Entry point
───────────
handle_sync_event(event)
  Called by the internal /internal/connections/sync endpoint.
  Performs registry upsert synchronously, then fires a background crawl task.

crawl_and_cache_schema(connection_id, org_id)
  Background asyncio coroutine.  Fetches credentials from Port 8400, builds a
  pool, runs schema discovery, persists the snapshot, fires Schema Sage hook.

startup_recovery()
  Called once at lifespan startup.  Re-queues pending/failed crawls so that a
  service restart does not leave connections permanently un-crawled.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

import httpx

logger = logging.getLogger("hiva.connection_sync")

# ── Shared helpers ────────────────────────────────────────────────────────────

async def _fetch_credentials(connection_id: str, platform_8400_url: str, secret: str) -> Dict[str, Any]:
    """
    GET /internal/connections/{id}/credentials from Port 8400.
    Returns the plaintext credential dict.
    Raises RuntimeError on failure.  Credentials are NOT logged.
    """
    url = f"{platform_8400_url}/internal/connections/{connection_id}/credentials"
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    url,
                    headers={"X-Internal-Secret": secret},
                )
            if resp.status_code == 200:
                return resp.json()
            raise RuntimeError(
                f"Port 8400 credential endpoint returned {resp.status_code}"
            )
        except httpx.HTTPError as exc:
            if attempt == 2:
                raise RuntimeError(
                    f"Could not reach Port 8400 after 3 attempts: {type(exc).__name__}"
                ) from exc
            await asyncio.sleep(2 ** attempt)  # 1s, 2s backoff
    # unreachable
    raise RuntimeError("Credential fetch failed")


async def _fire_schema_sage(
    connection_id: str,
    org_id: str,
    db_type: str,
    schema: Dict[str, Any],
    sage_url: str,
    secret: str,
    repo,  # SyncedConnectionRepository
) -> None:
    """
    POST schema to the Schema Sage onboarding hook.
    Fails gracefully — Schema Sage may not be deployed yet.
    """
    await repo.update_sage_status(connection_id, "in_progress")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                sage_url,
                json={
                    "connection_id": connection_id,
                    "org_id": org_id,
                    "db_type": db_type,
                    "schema": schema,
                },
                headers={"X-Internal-Secret": secret},
            )
        if resp.status_code < 300:
            # Onboard endpoint is async — it returns "accepted" immediately and
            # updates sage_onboarding_status itself when done.  We only set
            # in_progress here; the final status is set by onboard_handler.py.
            logger.info("Schema Sage onboard accepted for conn_id=%s", connection_id)
        else:
            logger.info(
                "Schema Sage returned %d for conn_id=%s — marking pending for retry",
                resp.status_code, connection_id,
            )
            await repo.update_sage_status(connection_id, "pending")
    except Exception as exc:
        # Schema Sage is not yet deployed — fail silently
        logger.info(
            "Schema Sage not reachable for conn_id=%s (%s) — pending for later retry",
            connection_id, type(exc).__name__,
        )
        await repo.update_sage_status(connection_id, "pending")


# ── Handle sync event ─────────────────────────────────────────────────────────

async def handle_sync_event(
    event: Dict[str, Any],
    platform_pool,   # asyncpg.Pool
) -> None:
    """
    Process a sync event received from Port 8400.

    This function is called from the HTTP handler synchronously (before the
    response is returned) to ensure the registry is up to date.  The schema
    crawl is dispatched as a background asyncio task.

    Actions handled:
      created       → upsert registry, dispatch crawl if status=active
      updated       → upsert registry metadata, mark schema stale, dispatch crawl
      status_changed→ update is_active, dispatch crawl if now active
      revoked       → mark inactive, evict pool
      tested        → no-op (test result is stored on Port 8400 side)
    """
    from app.repositories.synced_connection_repo import SyncedConnectionRepository
    from app.core.connection_manager import get_connection_manager
    from app.core.config import settings

    connection_id = event["connection_id"]
    org_id = event["org_id"]
    db_type = event["db_type"]
    action = event["action"]
    new_status = event.get("new_status")
    display_name = event.get("display_name", "")
    is_primary = event.get("is_primary", False)

    repo = SyncedConnectionRepository(platform_pool)

    if action == "revoked" or new_status == "revoked":
        await repo.revoke(connection_id)
        # Evict connection pool if it exists
        try:
            mgr = get_connection_manager()
            await mgr.evict_pool(connection_id)
        except Exception:
            pass
        logger.info("Sync: connection revoked conn_id=%s org=%s", connection_id, org_id)
        return

    is_active = new_status not in ("revoked", "error", "inactive")

    await repo.upsert(
        connection_id=connection_id,
        org_id=org_id,
        db_type=db_type,
        display_name=display_name,
        is_primary=is_primary,
        is_active=is_active,
    )

    if action == "updated":
        # Mark schema as stale so it will be re-crawled
        existing = await repo.get(connection_id)
        if existing and existing.get("schema_status") == "crawled":
            await repo.update_schema_status(connection_id, "stale")

    # Dispatch background crawl for active connections
    if new_status == "active" and action in ("created", "updated", "status_changed"):
        existing = await repo.get(connection_id)
        current_schema_status = (existing or {}).get("schema_status", "pending")

        # Skip if already crawling or freshly crawled (unless stale)
        if current_schema_status not in ("crawling", "crawled"):
            asyncio.create_task(
                crawl_and_cache_schema(
                    connection_id=connection_id,
                    org_id=org_id,
                    db_type=db_type,
                    platform_pool=platform_pool,
                    platform_8400_url=settings.PLATFORM_8400_INTERNAL_URL,
                    internal_secret=settings.INTERNAL_BRIDGE_SECRET or "",
                    sage_url=settings.SCHEMA_SAGE_ONBOARD_URL,
                )
            )
            logger.info(
                "Sync: crawl dispatched for conn_id=%s org=%s action=%s",
                connection_id, org_id, action,
            )

    elif action == "tested" and new_status == "active":
        # If a test brought the connection back to active and schema previously failed
        existing = await repo.get(connection_id)
        if existing and existing.get("schema_status") in ("failed", "stale"):
            asyncio.create_task(
                crawl_and_cache_schema(
                    connection_id=connection_id,
                    org_id=org_id,
                    db_type=db_type,
                    platform_pool=platform_pool,
                    platform_8400_url=settings.PLATFORM_8400_INTERNAL_URL,
                    internal_secret=settings.INTERNAL_BRIDGE_SECRET or "",
                    sage_url=settings.SCHEMA_SAGE_ONBOARD_URL,
                )
            )


# ── Background crawl worker ───────────────────────────────────────────────────

async def crawl_and_cache_schema(
    *,
    connection_id: str,
    org_id: str,
    db_type: str,
    platform_pool,
    platform_8400_url: str,
    internal_secret: str,
    sage_url: str,
) -> None:
    """
    Full schema crawl pipeline for a synced connection.

    1. Mark schema_status = 'crawling' (prevents concurrent duplicate crawls).
    2. Fetch plaintext credentials from Port 8400.
    3. Pre-warm pool in DynamicConnectionManager.
    4. Run schema discovery (INFORMATION_SCHEMA / MongoDB sample).
    5. Persist schema snapshot to org_schema_cache.
    6. Update schema_status = 'crawled'.
    7. Fire Schema Sage onboard trigger.

    On any error: schema_status = 'failed', error recorded.
    Entire operation times out after 5 minutes.
    Credentials never logged.
    """
    from app.repositories.synced_connection_repo import SyncedConnectionRepository
    from app.core.connection_manager import get_connection_manager
    from app.services.schema_discovery import discover_schema, save_schema_cache
    from app.core.config import settings

    repo = SyncedConnectionRepository(platform_pool)
    await repo.update_schema_status(connection_id, "crawling")

    try:
        await asyncio.wait_for(
            _do_crawl(
                connection_id=connection_id,
                org_id=org_id,
                db_type=db_type,
                platform_pool=platform_pool,
                platform_8400_url=platform_8400_url,
                internal_secret=internal_secret,
                sage_url=sage_url,
                repo=repo,
            ),
            timeout=300.0,
        )
    except asyncio.TimeoutError:
        logger.error(
            "Schema crawl timed out (>5 min) for conn_id=%s", connection_id
        )
        await repo.update_schema_status(
            connection_id, "failed", error="Crawl timed out after 5 minutes"
        )
    except Exception as exc:
        logger.error(
            "Schema crawl failed for conn_id=%s: %s", connection_id, exc
        )
        await repo.update_schema_status(connection_id, "failed", error=str(exc))


async def _do_crawl(
    *,
    connection_id: str,
    org_id: str,
    db_type: str,
    platform_pool,
    platform_8400_url: str,
    internal_secret: str,
    sage_url: str,
    repo,
) -> None:
    """Inner crawl logic (no timeout wrapper here — caller wraps in wait_for)."""
    from app.services.schema_discovery import discover_schema, save_schema_cache, get_cached_schema
    from app.core.connection_manager import get_connection_manager
    from app.core.config import settings

    logger.info("Starting schema crawl for conn_id=%s org=%s db_type=%s",
                connection_id, org_id, db_type)

    # 1. Fetch plaintext credentials from Port 8400
    creds = await _fetch_credentials(connection_id, platform_8400_url, internal_secret)

    # 2. Pre-warm pool (for SQL databases)
    if db_type in ("postgresql", "mysql"):
        try:
            mgr = get_connection_manager()
            await mgr.build_pool_from_plaintext(
                conn_id=connection_id,
                db_type=db_type,
                host=creds["host"],
                port=creds["port"],
                database_name=creds["database_name"],
                username=creds["username"],
                password=creds["password"],
                org_id=org_id,
            )
        except Exception as exc:
            raise RuntimeError(f"Pool build failed: {exc}") from exc

    # 3. Build synthetic conn_row (encryption_key_id='synced' → pool already warmed)
    conn_row: Dict[str, Any] = {
        "id": connection_id,
        "org_id": org_id,
        "db_type": db_type,
        "port": creds["port"],
        # Encrypted fields are empty placeholders — never decrypted for synced connections
        "host_encrypted": "",
        "database_name_encrypted": "",
        "username_encrypted": "",
        "encrypted_password": "",
        "encryption_key_id": "synced",
        "_plaintext": creds,  # Only used by MongoDB path
    }

    # 4. Discover schema
    mgr = get_connection_manager() if db_type != "mongodb" else None
    schema = await discover_schema(conn_row, org_id, mgr)

    # 5. Persist to org_schema_cache (FK to org_db_connections is satisfied by shadow row)
    await save_schema_cache(
        conn_id=connection_id,
        schema_json=schema,
        ttl_seconds=settings.SCHEMA_CACHE_TTL_SECONDS,
        platform_pool=platform_pool,
    )

    # 6. Update registry
    await repo.update_schema_status(connection_id, "crawled")
    logger.info(
        "Schema crawl complete: conn_id=%s tables=%d",
        connection_id, schema.get("included_tables", 0),
    )

    # 7. Fire Schema Sage trigger
    await _fire_schema_sage(
        connection_id=connection_id,
        org_id=org_id,
        db_type=db_type,
        schema=schema,
        sage_url=sage_url,
        secret=internal_secret,
        repo=repo,
    )


# ── Startup recovery ──────────────────────────────────────────────────────────

async def startup_recovery(platform_pool) -> None:
    """
    Re-queue schema crawls for connections that are active but un-crawled.
    Called once during FastAPI lifespan startup.

    Handles: service restarts mid-crawl (status='crawling'), first-time crawl
    failures (status='failed'), and missed events (status='pending' or 'stale').
    """
    from app.repositories.synced_connection_repo import SyncedConnectionRepository
    from app.core.config import settings

    repo = SyncedConnectionRepository(platform_pool)
    pending = await repo.list_pending_crawls()

    if not pending:
        logger.info("Startup recovery: no pending schema crawls found")
        return

    logger.info(
        "Startup recovery: re-queuing %d pending schema crawl(s)", len(pending)
    )

    for entry in pending:
        conn_id = entry["connection_id"]
        # Reset 'crawling' status — it was interrupted by a restart
        if entry["schema_status"] == "crawling":
            await repo.update_schema_status(conn_id, "pending")

        asyncio.create_task(
            crawl_and_cache_schema(
                connection_id=conn_id,
                org_id=entry["org_id"],
                db_type=entry["db_type"],
                platform_pool=platform_pool,
                platform_8400_url=settings.PLATFORM_8400_INTERNAL_URL,
                internal_secret=settings.INTERNAL_BRIDGE_SECRET or "",
                sage_url=settings.SCHEMA_SAGE_ONBOARD_URL,
            )
        )
        logger.debug("Recovery crawl queued: conn_id=%s", conn_id)
