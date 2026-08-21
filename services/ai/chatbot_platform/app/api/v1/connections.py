"""
Org DB Connection management endpoints for Port 8400.

All endpoints require a valid Bearer token (RS256 JWT, legacy UUID, or API key)
validated by get_current_agency_user from app.api.v1.agency.

Route prefix: /agency/connections  (registered in router.py)

Endpoint map
────────────
  POST   /agency/connections/test          — test before save (static before /{id})
  POST   /agency/connections               — create + auto-test + emit event
  GET    /agency/connections               — list all (masked, no decrypt)
  GET    /agency/connections/{id}          — get single (decrypted + masked)
  PUT    /agency/connections/{id}          — full update (re-encrypt all)
  PATCH  /agency/connections/{id}          — partial update / credential rotation
  DELETE /agency/connections/{id}          — soft-delete (status=revoked)
  POST   /agency/connections/{id}/test     — test existing by ID
  POST   /agency/connections/{id}/activate — set status=active
  POST   /agency/connections/{id}/deactivate — set status=inactive

Security
────────
  • Every DB query includes org_id = org.id (enforced here, not just in caller)
  • Credentials never returned in any response
  • Encrypted at rest via AES-256-GCM envelope encryption
  • Credential rotation re-encrypts with a fresh DEK atomically
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, and_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.api.v1.agency import get_current_agency_user
from app.core.credential_crypto import (
    get_crypto,
    is_crypto_available,
    _zero_bytes,
)
from app.models.organization import Organization
from app.models.connection import OrgDbConnection
from app.schemas.connection import (
    CreateConnectionResponse,
    OrgConnectionIn,
    OrgConnectionOut,
    OrgConnectionPatch,
    OrgConnectionTestIn,
    TestResult,
)
from app.services.database_connector import test_connection as run_test
from app.services.event_emitter import emit_connection_event

logger = logging.getLogger("hiva.platform.connections")

router = APIRouter(prefix="/agency/connections", tags=["connections"])


# ── Guard ─────────────────────────────────────────────────────────────────────

def _require_crypto():
    if not is_crypto_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Database connection feature is not configured. "
                "Set MASTER_ENCRYPTION_KEY (or configure Vault) and restart the service."
            ),
        )


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _get_connection_or_404(
    conn_id: uuid.UUID,
    org_id: uuid.UUID,
    db: AsyncSession,
) -> OrgDbConnection:
    """Fetch a non-revoked connection scoped to the caller's org. 404 on miss."""
    result = await db.execute(
        select(OrgDbConnection).where(
            and_(
                OrgDbConnection.id == conn_id,
                OrgDbConnection.org_id == org_id,
                OrgDbConnection.status != "revoked",
            )
        )
    )
    conn = result.scalar_one_or_none()
    if not conn:
        raise HTTPException(status_code=404, detail="Connection not found")
    return conn


def _decrypt_and_build_out(row: OrgDbConnection, org_id: str) -> OrgConnectionOut:
    """Decrypt host/db/user, build masked response. Zeros DEK immediately."""
    crypto = get_crypto()
    dek = crypto.unwrap_dek(row.encryption_key_id, org_id)
    try:
        plain = crypto.decrypt_connection(
            {
                "host": row.host_encrypted,
                "database_name": row.database_name_encrypted,
                "username": row.username_encrypted,
            },
            dek,
        )
    finally:
        _zero_bytes(dek)
    return OrgConnectionOut.from_model(
        row,
        decrypted_host=plain["host"],
        decrypted_db=plain["database_name"],
        decrypted_user=plain["username"],
    )


async def _emit(
    *,
    org_id: str,
    connection_id: str,
    action: str,
    db_type: str,
    purpose: str,
    new_status: str | None = None,
) -> None:
    """Fire-and-forget event emission. Never blocks the response.

    Only 'analytics'-purpose connections are ever synced to admin_chat — its HivaLink/DHIS2
    NL2SQL resolution (synced_connections.get_primary(), a bare `WHERE org_id=... AND
    is_primary=TRUE LIMIT 1` with no purpose concept of its own) has no way to distinguish two
    simultaneous primaries once a 'vetting' connection can coexist with an 'analytics' one for
    the same org (see alembic 016). admin_chat never needs to know about HivaTrace connections
    at all — they're queried directly by chatbot_platform's own hip_pool_manager — so the
    correct fix is to simply never tell it about them, rather than teach a second service about
    purpose scoping it doesn't otherwise need.
    """
    if purpose != "analytics":
        return
    try:
        from app.core.config import settings
        await emit_connection_event(
            org_id=org_id,
            connection_id=connection_id,
            action=action,
            db_type=db_type,
            new_status=new_status,
            admin_chat_url=settings.ADMIN_CHAT_INTERNAL_URL,
            max_retries=settings.EVENT_MAX_RETRIES,
        )
    except Exception as exc:
        logger.warning("Event emission error (non-fatal): %s", exc)


async def _clear_primary_flag(org_id: uuid.UUID, purpose: str, db: AsyncSession) -> None:
    """Un-set is_primary on all active connections for this org AND purpose — scoped the same
    way as uq_org_primary_active (alembic 016), since an org may have a primary connection for
    each purpose simultaneously (e.g. one HivaLink analytics DB, one HivaTrace claims DB)."""
    await db.execute(
        update(OrgDbConnection)
        .where(
            and_(
                OrgDbConnection.org_id == org_id,
                OrgDbConnection.purpose == purpose,
                OrgDbConnection.is_primary.is_(True),
                OrgDbConnection.status != "revoked",
            )
        )
        .values(is_primary=False, updated_at=datetime.now(timezone.utc))
    )


# ══════════════════════════════════════════════════════════════════════════════
# IMPORTANT: static sub-paths (/test) must be registered BEFORE /{id}
# ══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/test",
    response_model=TestResult,
    summary="Test connection credentials before saving",
)
async def test_before_create(
    body: OrgConnectionTestIn,
    org: Organization = Depends(get_current_agency_user),
    _: None = Depends(_require_crypto),
) -> TestResult:
    """
    Validate connectivity with the supplied credentials WITHOUT persisting anything.
    Credentials are used in memory only and immediately discarded.
    Never logged.
    """
    result = await run_test(
        db_type=body.db_type,
        host=body.host,
        port=body.port,
        database_name=body.database_name,
        username=body.username,
        password=body.password,
        ssl_mode=body.ssl_mode,
    )
    return TestResult(**result)


# ── Create ────────────────────────────────────────────────────────────────────

@router.post(
    "",
    response_model=CreateConnectionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new database connection",
)
async def create_connection(
    body: OrgConnectionIn,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> CreateConnectionResponse:
    """
    1. Encrypt all credential fields with a fresh DEK.
    2. Wrap DEK via Vault Transit or HKDF local.
    3. Persist row (status=testing).
    4. Run auto-test; update status to active or error.
    5. Emit event to Port 8001.
    6. Return masked connection + test result.

    If the test fails the row is kept (status=error) so the admin can inspect
    and retry without re-entering credentials.
    """
    crypto = get_crypto()

    # Check display_name uniqueness per org
    existing_name = await db.execute(
        select(OrgDbConnection).where(
            and_(
                OrgDbConnection.org_id == org.id,
                OrgDbConnection.display_name == body.display_name,
                OrgDbConnection.status != "revoked",
            )
        )
    )
    if existing_name.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A connection named '{body.display_name}' already exists for your org.",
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
        key_id = crypto.wrap_dek(dek, str(org.id))
    finally:
        _zero_bytes(dek)

    # Optionally encrypt SSL CA cert
    ssl_ca_enc = None
    if body.ssl_ca_cert:
        dek2 = crypto.generate_dek()
        try:
            ssl_ca_enc = crypto.encrypt_field(body.ssl_ca_cert, dek2)
        finally:
            _zero_bytes(dek2)

    # If this is the primary, clear existing primary flag first (scoped to this purpose)
    if body.is_primary:
        await _clear_primary_flag(org.id, body.purpose, db)

    # Persist
    conn_row = OrgDbConnection(
        org_id=org.id,
        display_name=body.display_name,
        db_type=body.db_type,
        purpose=body.purpose,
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
        status="testing",
        created_by=str(org.id),
    )
    db.add(conn_row)
    await db.commit()
    await db.refresh(conn_row)

    # Auto-test with plaintext credentials (still in local scope)
    test_res = await run_test(
        db_type=body.db_type,
        host=body.host,
        port=body.port,
        database_name=body.database_name,
        username=body.username,
        password=body.password,
        ssl_mode=body.ssl_mode,
    )

    # Update status based on test
    new_status = "active" if test_res["success"] else "error"
    conn_row.status = new_status
    conn_row.last_tested_at = datetime.now(timezone.utc)
    conn_row.last_test_error = test_res.get("error") if not test_res["success"] else None
    await db.commit()
    await db.refresh(conn_row)

    # Emit event to Port 8001 (non-blocking)
    import asyncio
    asyncio.create_task(
        _emit(
            org_id=str(org.id),
            connection_id=str(conn_row.id),
            action="created",
            db_type=body.db_type,
            purpose=body.purpose,
            new_status=new_status,
        )
    )

    out = _decrypt_and_build_out(conn_row, str(org.id))
    return CreateConnectionResponse(
        connection=out,
        test_result=TestResult(**test_res),
    )


# ── List ──────────────────────────────────────────────────────────────────────

@router.get(
    "",
    response_model=List[OrgConnectionOut],
    summary="List all database connections for the org",
)
async def list_connections(
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> List[OrgConnectionOut]:
    """
    Returns all non-revoked connections scoped to the caller's org.
    Host/db/username shown as masked placeholders (no decrypt on list for perf).
    Use GET /{id} to see full masked detail.
    """
    result = await db.execute(
        select(OrgDbConnection)
        .where(
            and_(
                OrgDbConnection.org_id == org.id,
                OrgDbConnection.status != "revoked",
            )
        )
        .order_by(OrgDbConnection.is_primary.desc(), OrgDbConnection.created_at.desc())
    )
    rows = result.scalars().all()
    return [OrgConnectionOut.from_model(r) for r in rows]


# ── Get single ────────────────────────────────────────────────────────────────

@router.get(
    "/{conn_id}",
    response_model=OrgConnectionOut,
    summary="Get a single connection (decrypted and masked)",
)
async def get_connection(
    conn_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> OrgConnectionOut:
    row = await _get_connection_or_404(conn_id, org.id, db)
    return _decrypt_and_build_out(row, str(org.id))


# ── Full update ───────────────────────────────────────────────────────────────

@router.put(
    "/{conn_id}",
    response_model=OrgConnectionOut,
    summary="Full update — re-encrypts all credential fields",
)
async def update_connection(
    conn_id: uuid.UUID,
    body: OrgConnectionIn,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> OrgConnectionOut:
    """Replace all connection details. Generates a fresh DEK for this update.

    `body.purpose` is intentionally ignored: purpose is fixed at creation, since it determines
    which (org_id, purpose) uniqueness bucket this row's is_primary flag lives in — changing it
    on an existing row would need the same clear-then-set dance as flipping is_primary itself,
    which isn't something this endpoint's "full replace" semantics are meant to also do.
    """
    row = await _get_connection_or_404(conn_id, org.id, db)

    # Check display_name uniqueness if changed
    if body.display_name != row.display_name:
        conflict = await db.execute(
            select(OrgDbConnection).where(
                and_(
                    OrgDbConnection.org_id == org.id,
                    OrgDbConnection.display_name == body.display_name,
                    OrgDbConnection.status != "revoked",
                    OrgDbConnection.id != conn_id,
                )
            )
        )
        if conflict.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A connection named '{body.display_name}' already exists.",
            )

    crypto = get_crypto()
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
        key_id = crypto.wrap_dek(dek, str(org.id))
    finally:
        _zero_bytes(dek)

    if body.is_primary and not row.is_primary:
        await _clear_primary_flag(org.id, row.purpose, db)

    row.display_name = body.display_name
    row.db_type = body.db_type
    row.host_encrypted = encrypted["host"]
    row.port = body.port
    row.database_name_encrypted = encrypted["database_name"]
    row.username_encrypted = encrypted["username"]
    row.encrypted_password = encrypted["password"]
    row.encryption_key_id = key_id
    row.ssl_mode = body.ssl_mode
    row.extra_options = body.extra_options
    row.is_primary = body.is_primary
    row.updated_at = datetime.now(timezone.utc)

    await db.commit()
    await db.refresh(row)

    if row.purpose == "vetting":
        # PUT always re-encrypts (fresh DEK, possibly new credentials) — a cached HIP pool would
        # otherwise keep using the old ones.
        from app.core.hip_pool_manager import get_hip_pool_manager
        await get_hip_pool_manager().evict_pool(str(row.id))

    import asyncio
    asyncio.create_task(
        _emit(
            org_id=str(org.id),
            connection_id=str(row.id),
            action="updated",
            db_type=row.db_type,
            purpose=row.purpose,
            new_status=row.status,
        )
    )

    return _decrypt_and_build_out(row, str(org.id))


# ── Partial update / credential rotation ─────────────────────────────────────

@router.patch(
    "/{conn_id}",
    response_model=OrgConnectionOut,
    summary="Partial update — rotate password or update metadata",
)
async def patch_connection(
    conn_id: uuid.UUID,
    body: OrgConnectionPatch,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> OrgConnectionOut:
    """
    Partial update. If `password` is supplied, performs full credential rotation:
      1. Unwrap existing DEK, decrypt all fields.
      2. Generate fresh DEK.
      3. Re-encrypt all fields (with new password).
      4. Wrap new DEK.
      5. Atomically update DB row — old DEK is invalidated.
    """
    row = await _get_connection_or_404(conn_id, org.id, db)
    crypto = get_crypto()

    if body.display_name is not None:
        # Check uniqueness
        if body.display_name != row.display_name:
            conflict = await db.execute(
                select(OrgDbConnection).where(
                    and_(
                        OrgDbConnection.org_id == org.id,
                        OrgDbConnection.display_name == body.display_name,
                        OrgDbConnection.status != "revoked",
                        OrgDbConnection.id != conn_id,
                    )
                )
            )
            if conflict.scalar_one_or_none():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"A connection named '{body.display_name}' already exists.",
                )
        row.display_name = body.display_name

    if body.ssl_mode is not None:
        row.ssl_mode = body.ssl_mode

    if body.extra_options is not None:
        row.extra_options = body.extra_options

    if body.is_primary is not None:
        if body.is_primary and not row.is_primary:
            await _clear_primary_flag(org.id, row.purpose, db)
        row.is_primary = body.is_primary

    # Credential rotation — full re-encrypt with a fresh DEK
    if body.password is not None:
        old_dek = crypto.unwrap_dek(row.encryption_key_id, str(org.id))
        try:
            old_plain = crypto.decrypt_connection(
                {
                    "host": row.host_encrypted,
                    "database_name": row.database_name_encrypted,
                    "username": row.username_encrypted,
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
            new_key_id = crypto.wrap_dek(new_dek, str(org.id))
        finally:
            _zero_bytes(new_dek)

        row.host_encrypted = new_enc["host"]
        row.database_name_encrypted = new_enc["database_name"]
        row.username_encrypted = new_enc["username"]
        row.encrypted_password = new_enc["password"]
        row.encryption_key_id = new_key_id

    row.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)

    if body.password is not None and row.purpose == "vetting":
        # Credentials changed — a cached HIP pool would otherwise keep using the old password.
        from app.core.hip_pool_manager import get_hip_pool_manager
        await get_hip_pool_manager().evict_pool(str(row.id))

    import asyncio
    asyncio.create_task(
        _emit(
            org_id=str(org.id),
            connection_id=str(row.id),
            action="updated",
            db_type=row.db_type,
            purpose=row.purpose,
            new_status=row.status,
        )
    )

    return _decrypt_and_build_out(row, str(org.id))


# ── Soft delete ───────────────────────────────────────────────────────────────

@router.delete(
    "/{conn_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a connection (sets status=revoked)",
)
async def delete_connection(
    conn_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> None:
    row = await _get_connection_or_404(conn_id, org.id, db)
    row.status = "revoked"
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()

    if row.purpose == "vetting":
        from app.core.hip_pool_manager import get_hip_pool_manager
        await get_hip_pool_manager().evict_pool(str(conn_id))

    import asyncio
    asyncio.create_task(
        _emit(
            org_id=str(org.id),
            connection_id=str(conn_id),
            action="revoked",
            db_type=row.db_type,
            purpose=row.purpose,
            new_status="revoked",
        )
    )


# ── Test existing ─────────────────────────────────────────────────────────────

@router.post(
    "/{conn_id}/test",
    response_model=TestResult,
    summary="Test an existing connection by ID",
)
async def test_connection_by_id(
    conn_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> TestResult:
    """Decrypt stored credentials, run test, update last_tested_at and status."""
    row = await _get_connection_or_404(conn_id, org.id, db)
    crypto = get_crypto()

    dek = crypto.unwrap_dek(row.encryption_key_id, str(org.id))
    try:
        plain = crypto.decrypt_connection(
            {
                "host": row.host_encrypted,
                "database_name": row.database_name_encrypted,
                "username": row.username_encrypted,
                "password": row.encrypted_password,
            },
            dek,
        )
    finally:
        _zero_bytes(dek)

    test_res = await run_test(
        db_type=row.db_type,
        host=plain["host"],
        port=row.port,
        database_name=plain["database_name"],
        username=plain["username"],
        password=plain["password"],
        ssl_mode=row.ssl_mode,
    )

    # Update diagnostics
    row.last_tested_at = datetime.now(timezone.utc)
    row.last_test_error = test_res.get("error") if not test_res["success"] else None
    if test_res["success"] and row.status == "error":
        row.status = "active"
    elif not test_res["success"] and row.status == "active":
        row.status = "error"
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()

    return TestResult(**test_res)


# ── Activate ──────────────────────────────────────────────────────────────────

@router.post(
    "/{conn_id}/activate",
    response_model=OrgConnectionOut,
    summary="Set connection status to active",
)
async def activate_connection(
    conn_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> OrgConnectionOut:
    row = await _get_connection_or_404(conn_id, org.id, db)
    row.status = "active"
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)

    import asyncio
    asyncio.create_task(
        _emit(
            org_id=str(org.id),
            connection_id=str(row.id),
            action="status_changed",
            db_type=row.db_type,
            purpose=row.purpose,
            new_status="active",
        )
    )

    return _decrypt_and_build_out(row, str(org.id))


# ── Deactivate ────────────────────────────────────────────────────────────────

@router.post(
    "/{conn_id}/deactivate",
    response_model=OrgConnectionOut,
    summary="Set connection status to inactive",
)
async def deactivate_connection(
    conn_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_require_crypto),
) -> OrgConnectionOut:
    row = await _get_connection_or_404(conn_id, org.id, db)
    row.status = "inactive"
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)

    if row.purpose == "vetting":
        from app.core.hip_pool_manager import get_hip_pool_manager
        await get_hip_pool_manager().evict_pool(str(row.id))

    import asyncio
    asyncio.create_task(
        _emit(
            org_id=str(org.id),
            connection_id=str(row.id),
            action="status_changed",
            db_type=row.db_type,
            purpose=row.purpose,
            new_status="inactive",
        )
    )

    return _decrypt_and_build_out(row, str(org.id))
