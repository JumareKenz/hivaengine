"""
/api/v1/agency/connections* – Org DB connection management endpoints.

Endpoint map (all Bearer JWT, org scoped from token claims)
───────────────────────────────────────────────────────────
  GET    /api/v1/agency/connections
  POST   /api/v1/agency/connections              # create + auto-test
  POST   /api/v1/agency/connections/test         # test before create (no ID)  ← MUST be before /:id
  GET    /api/v1/agency/connections/:id
  PATCH  /api/v1/agency/connections/:id          # partial update
  DELETE /api/v1/agency/connections/:id
  POST   /api/v1/agency/connections/:id/test     # test existing by ID
  POST   /api/v1/agency/connections/:id/refresh-schema
  GET    /api/v1/agency/connections/:id/schema   # return cached schema

Route ordering note
───────────────────
FastAPI resolves routes in registration order at the SAME path level.
'/test' (static) is registered before '/{conn_id}' (parameterised) so that
POST /connections/test does NOT match as conn_id="test".

Response contract (frontend must match)
────────────────────────────────────────
  List / GET  → OrgConnectionOut[]  / OrgConnectionOut
  Create      → CreateConnectionResponse  (wraps OrgConnectionOut in "connection" key)
  Test        → TestResult
  Schema      → SchemaResponse
  Delete      → 204 No Content
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.config import settings
from app.core.credential_crypto import get_crypto, _zero_bytes
from app.core.connection_manager import get_connection_manager
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.models.org import (
    CreateConnectionResponse,
    OrgConnectionIn,
    OrgConnectionOut,
    OrgConnectionPatch,
    OrgConnectionTestIn,
    SchemaResponse,
    TestResult,
)
from app.repositories.org_connection_repo import OrgConnectionRepository
from app.services.schema_discovery import (
    get_cached_schema,
    refresh_schema_cache,
)

from .auth import OrgUser, require_org_admin_scoped, require_org_member_scoped

_require_hivalink_admin = require_org_admin_scoped("hivalink")
_require_hivalink_member = require_org_member_scoped("hivalink")

logger = logging.getLogger("hiva.agency.connections")

router = APIRouter()


# ── Dependency: platform DB guard ─────────────────────────────────────────────

def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Platform database is not configured. "
                "Set PLATFORM_DB_URL and restart the service."
            ),
        )


# ── Helper: decrypt + build masked response ───────────────────────────────────

def _build_masked_out(
    row: Dict[str, Any],
    org_id: str,
    *,
    decrypt: bool = True,
) -> OrgConnectionOut:
    """
    If decrypt=True: unwrap DEK, decrypt host/db/user, build masked OrgConnectionOut,
    zero DEK.  If decrypt=False: return with placeholder masks (used for list
    when we want to avoid N decryptions per list call).
    """
    if not decrypt:
        return OrgConnectionOut.from_row(row)

    crypto = get_crypto()
    dek = crypto.unwrap_dek(row["encryption_key_id"], org_id)
    try:
        plain = crypto.decrypt_connection(
            {
                "host": row["host_encrypted"],
                "database_name": row["database_name_encrypted"],
                "username": row["username_encrypted"],
            },
            dek,
        )
    finally:
        _zero_bytes(dek)

    return OrgConnectionOut.from_row(
        row,
        decrypted_host=plain["host"],
        decrypted_db=plain["database_name"],
        decrypted_user=plain["username"],
    )


# ────────────────────────────────────────────────────────────────────────────
# IMPORTANT: Static sub-paths registered BEFORE parameterised /{conn_id}
# ────────────────────────────────────────────────────────────────────────────

@router.post(
    "/test",
    response_model=TestResult,
    summary="Test a connection before saving (no ID required)",
    status_code=status.HTTP_200_OK,
)
async def test_before_create(
    body: OrgConnectionTestIn,
    user: OrgUser = Depends(_require_hivalink_admin),
    _: None = Depends(_require_platform_db),
) -> TestResult:
    """
    Validate connectivity with the supplied credentials WITHOUT persisting
    anything.  Credentials are used in memory and immediately discarded.
    Never logged.
    """
    manager = get_connection_manager()
    result = await manager.test_connection(
        host=body.host,
        port=body.port,
        db_type=body.db_type,
        database_name=body.database_name,
        username=body.username,
        password=body.password,
        ssl_mode=body.ssl_mode,
    )
    return TestResult(**result)


# ────────────────────────────────────────────────────────────────────────────
# CRUD list + create
# ────────────────────────────────────────────────────────────────────────────

@router.get(
    "",
    response_model=List[OrgConnectionOut],
    summary="List all DB connections for the caller's org",
)
async def list_connections(
    user: OrgUser = Depends(_require_hivalink_member),
    _: None = Depends(_require_platform_db),
) -> List[OrgConnectionOut]:
    """
    Returns all non-revoked connections for the caller's org.
    Fields are masked (no credentials returned).
    For performance, host/db/user decryption is skipped on list; only the
    masked placeholders are shown.  Use GET /:id for full masked details.
    """
    repo = OrgConnectionRepository(get_platform_db())
    rows = await repo.list_by_org(user.org_id)
    return [_build_masked_out(r, user.org_id, decrypt=False) for r in rows]


@router.post(
    "",
    response_model=CreateConnectionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new DB connection (create + auto-test)",
)
async def create_connection(
    body: OrgConnectionIn,
    request: Request,
    user: OrgUser = Depends(_require_hivalink_admin),
    _: None = Depends(_require_platform_db),
) -> CreateConnectionResponse:
    """
    1. Validate input.
    2. Encrypt all credential fields with a freshly generated DEK.
    3. Wrap DEK with the org KEK (Vault transit or HKDF local).
    4. Insert row with status='testing'.
    5. Run auto-test; update status to 'active' or 'error'.
    6. Return masked connection object.

    If the connection test fails the row is still persisted (status='error')
    so the admin can inspect and retry without re-entering credentials.
    """
    crypto = get_crypto()
    repo = OrgConnectionRepository(get_platform_db())

    # Check org connection limit
    existing = await repo.list_by_org(user.org_id)
    # Count active + testing (not revoked/error)
    active_count = sum(
        1 for r in existing
        if r.get("status") in ("active", "testing")
    )
    if active_count >= settings.MAX_POOLS_PER_ORG:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Connection limit ({settings.MAX_POOLS_PER_ORG}) reached for your org. "
                "Delete an existing connection before adding a new one."
            ),
        )

    # Encrypt credential fields
    dek = crypto.generate_dek()
    try:
        encrypted = crypto.encrypt_connection(
            {
                "host": body.host,
                "database_name": body.database_name,
                "username": body.username,
                "password": body.password,
            },
            dek,
        )
        key_id = crypto.wrap_dek(dek, user.org_id)
    finally:
        _zero_bytes(dek)

    # Persist row
    ssl_ca_enc = None
    if body.ssl_ca_cert:
        dek2 = crypto.generate_dek()
        try:
            ssl_ca_enc = crypto.encrypt_field(body.ssl_ca_cert, dek2)
        finally:
            _zero_bytes(dek2)

    row = await repo.create(
        org_id=user.org_id,
        display_name=body.display_name,
        db_type=body.db_type,
        host_encrypted=encrypted["host"],
        port=body.port,
        database_name_encrypted=encrypted["database_name"],
        username_encrypted=encrypted["username"],
        encrypted_password=encrypted["password"],
        encryption_key_id=key_id,
        ssl_mode=body.ssl_mode,
        ssl_ca_cert_encrypted=ssl_ca_enc,
        extra_options=body.extra_options,
        is_primary=body.is_primary,
        created_by=user.user_id,
    )
    conn_id = row["id"]

    # Auto-test (don't let test failure prevent the response)
    manager = get_connection_manager()
    test_result = await manager.test_connection_by_row(row, user.org_id)
    await repo.update_test_result(
        conn_id, user.org_id,
        success=test_result["success"],
        error=test_result.get("message") if not test_result["success"] else None,
    )

    # Re-fetch to get final status
    final_row = await repo.get_by_id(conn_id, user.org_id)
    out = _build_masked_out(final_row, user.org_id, decrypt=True)
    return CreateConnectionResponse(connection=out)


# ────────────────────────────────────────────────────────────────────────────
# Parameterised /{conn_id} routes
# ────────────────────────────────────────────────────────────────────────────

@router.get(
    "/{conn_id}",
    response_model=OrgConnectionOut,
    summary="Get a single connection (masked)",
)
async def get_connection(
    conn_id: str,
    user: OrgUser = Depends(_require_hivalink_member),
    _: None = Depends(_require_platform_db),
) -> OrgConnectionOut:
    row = await _get_row_or_404(conn_id, user.org_id)
    return _build_masked_out(row, user.org_id, decrypt=True)


@router.patch(
    "/{conn_id}",
    response_model=OrgConnectionOut,
    summary="Partial update – password is optional; omit to keep existing",
)
async def update_connection(
    conn_id: str,
    body: OrgConnectionPatch,
    user: OrgUser = Depends(_require_hivalink_admin),
    _: None = Depends(_require_platform_db),
) -> OrgConnectionOut:
    """
    Update non-credential fields freely.
    If ``password`` is supplied, ALL credential fields are re-encrypted with
    a freshly rotated DEK (the old DEK is effectively abandoned).
    """
    repo = OrgConnectionRepository(get_platform_db())
    existing = await _get_row_or_404(conn_id, user.org_id)

    updates: Dict[str, Any] = {}

    if body.display_name is not None:
        updates["display_name"] = body.display_name
    if body.ssl_mode is not None:
        updates["ssl_mode"] = body.ssl_mode
    if body.extra_options is not None:
        updates["extra_options"] = body.extra_options
    if body.is_primary is not None:
        updates["is_primary"] = body.is_primary

    if body.password is not None:
        # Full credential re-encryption: decrypt existing host/db/user,
        # generate new DEK, re-encrypt everything including new password
        crypto = get_crypto()
        old_dek = crypto.unwrap_dek(existing["encryption_key_id"], user.org_id)
        try:
            old_plain = crypto.decrypt_connection(
                {
                    "host": existing["host_encrypted"],
                    "database_name": existing["database_name_encrypted"],
                    "username": existing["username_encrypted"],
                },
                old_dek,
            )
        finally:
            _zero_bytes(old_dek)

        new_dek = crypto.generate_dek()
        try:
            new_enc = crypto.encrypt_connection(
                {
                    "host": old_plain["host"],
                    "database_name": old_plain["database_name"],
                    "username": old_plain["username"],
                    "password": body.password,
                },
                new_dek,
            )
            new_key_id = crypto.wrap_dek(new_dek, user.org_id)
        finally:
            _zero_bytes(new_dek)

        updates.update(
            host_encrypted=new_enc["host"],
            database_name_encrypted=new_enc["database_name"],
            username_encrypted=new_enc["username"],
            encrypted_password=new_enc["password"],
            encryption_key_id=new_key_id,
        )
        # Evict any existing pool so it reconnects with new creds
        try:
            manager = get_connection_manager()
            await manager.evict_pool(conn_id)
        except Exception:
            pass

    if body.ssl_ca_cert is not None:
        crypto = get_crypto()
        ca_dek = crypto.generate_dek()
        try:
            updates["ssl_ca_cert_encrypted"] = crypto.encrypt_field(
                body.ssl_ca_cert, ca_dek
            )
        finally:
            _zero_bytes(ca_dek)

    updated = await repo.update(conn_id, user.org_id, **updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Connection not found")

    return _build_masked_out(updated, user.org_id, decrypt=True)


@router.delete(
    "/{conn_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a connection (sets status=revoked)",
)
async def delete_connection(
    conn_id: str,
    user: OrgUser = Depends(_require_hivalink_admin),
    _: None = Depends(_require_platform_db),
) -> None:
    repo = OrgConnectionRepository(get_platform_db())
    deleted = await repo.delete(conn_id, user.org_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Connection not found")

    # Evict pool from memory
    try:
        manager = get_connection_manager()
        await manager.evict_pool(conn_id)
    except Exception:
        pass


# ── Test existing connection by ID ────────────────────────────────────────────

@router.post(
    "/{conn_id}/test",
    response_model=TestResult,
    summary="Test an existing connection by ID",
)
async def test_connection_by_id(
    conn_id: str,
    user: OrgUser = Depends(_require_hivalink_admin),
    _: None = Depends(_require_platform_db),
) -> TestResult:
    """
    Decrypt credentials for the stored connection, open a test connection,
    record result in last_tested_at / last_test_error, return TestResult.
    """
    repo = OrgConnectionRepository(get_platform_db())
    row = await _get_row_or_404(conn_id, user.org_id)

    manager = get_connection_manager()
    result = await manager.test_connection_by_row(row, user.org_id)

    # Persist result
    await repo.update_test_result(
        conn_id, user.org_id,
        success=result["success"],
        error=result.get("message") if not result["success"] else None,
    )

    return TestResult(**result)


# ── Schema endpoints ──────────────────────────────────────────────────────────

@router.post(
    "/{conn_id}/refresh-schema",
    response_model=SchemaResponse,
    summary="Re-discover and cache DB schema for this connection",
)
async def refresh_schema(
    conn_id: str,
    user: OrgUser = Depends(_require_hivalink_member),
    _: None = Depends(_require_platform_db),
) -> SchemaResponse:
    """
    Crawl the org's DB schema via INFORMATION_SCHEMA and persist in cache.
    Also updates schema_snapshot_at on the connection record.
    Returns the fresh schema snapshot.
    """
    repo = OrgConnectionRepository(get_platform_db())
    row = await _get_row_or_404(conn_id, user.org_id)

    if row.get("status") != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Connection is not active (status={row.get('status')}). "
                "Run a test first to verify connectivity."
            ),
        )

    manager = get_connection_manager()
    platform_pool = get_platform_db()

    schema = await refresh_schema_cache(
        conn_row=row,
        org_id=user.org_id,
        manager=manager,
        platform_pool=platform_pool,
        ttl_seconds=settings.SCHEMA_CACHE_TTL_SECONDS,
    )

    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    await repo.update(
        conn_id, user.org_id,
        schema_snapshot_at=now,
    )

    return SchemaResponse(
        connection_id=conn_id,
        schema_data=schema,
        cached=False,  # freshly computed
        captured_at=now,
        expires_at=now + timedelta(seconds=settings.SCHEMA_CACHE_TTL_SECONDS),
    )


@router.get(
    "/{conn_id}/schema",
    response_model=SchemaResponse,
    summary="Return cached DB schema for this connection",
)
async def get_schema(
    conn_id: str,
    user: OrgUser = Depends(_require_hivalink_member),
    _: None = Depends(_require_platform_db),
) -> SchemaResponse:
    """
    Returns the cached schema snapshot.  If the cache has expired or is
    missing, returns schema=null and cached=False — the caller should POST
    to /refresh-schema to populate it.
    """
    await _get_row_or_404(conn_id, user.org_id)  # 404 guard

    platform_pool = get_platform_db()
    schema = await get_cached_schema(conn_id, platform_pool)

    from datetime import datetime, timezone
    captured_at = None
    expires_at = None
    if schema:
        captured_str = schema.get("captured_at")
        if captured_str:
            try:
                captured_at = datetime.fromisoformat(captured_str)
            except Exception:
                pass

    return SchemaResponse(
        connection_id=conn_id,
        schema_data=schema,
        cached=schema is not None,
        captured_at=captured_at,
    )


# ── Shared helper ─────────────────────────────────────────────────────────────

async def _get_row_or_404(conn_id: str, org_id: str) -> Dict[str, Any]:
    """Fetch a connection row, raising 404 if not found or not owned by org."""
    repo = OrgConnectionRepository(get_platform_db())
    row = await repo.get_by_id(conn_id, org_id)
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Connection '{conn_id}' not found.",
        )
    return row
