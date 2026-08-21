"""Agency self-service API endpoints for state health administrators."""

import hashlib
import logging
import secrets
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

import bcrypt
import jwt as pyjwt
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from app.api.deps import get_db, get_current_org
from app.core.config import settings
from app.core.security import hash_api_key
from app.models.chatbot import Chatbot, ChatbotStatus
from app.models.conversation import Conversation, Message, MessageRole
from app.models.document import Document, DocumentChunk, DocumentStatus
from app.models.organization import ApiKey, Organization
from app.models.support_ticket import SupportTicket, TicketPriority, TicketStatus
from app.models.user import User
from app.services.email_service import send_email
from app.services.agency_analytics import (
    get_hourly_activity,
    get_intent_distribution,
    get_org_summary,
    get_top_queries,
    parse_period,
    VALID_PERIODS,
)
from app.schemas.agency import (
    AgencyChatbotCreate,
    AgencyChatbotResponse,
    AgencyUserLogin,
    AgencyUserResponse,
    AnalyticsSummary,
    AnalyticsSummaryResponse,
    AnomaliesResponse,
    AuditLogEntry,
    ChatbotTemplate,
    ChatbotUpdateRequest,
    ConversationSummary,
    DocumentMetadata,
    DocumentStatusResponse,
    DocumentUploadResponse,
    EmbedCodeResponse,
    FlaggedSession,
    HourlyActivityItem,
    IntentItem,
    ProcessingProgress,
    QualityMetrics,
    AgencySignupRequest,
    SupportTicketCreate,
    SupportTicketDetail,
    SupportTicketResponse,
    TopQueryItem,
    UnifiedUploadOut,
    UserAcceptInviteRequest,
    UserInviteRequest,
    UserInviteResponse,
    UserSummary,
    UserUpdateMeRequest,
    ValidationResult,
)
from app.services.orchestrator_client import list_structured_datasets
from app.schemas.chatbot import ChatbotResponse
from app.schemas.common import PaginatedResponse
from app.services.slug_generator import generate_unique_slug
from app.services.validation_service import DocumentValidator
from app.tasks.document_tasks import process_document_task, delete_document_task
from app.safety.grounding_firewall import check_grounding

router = APIRouter(prefix="/agency", tags=["agency"])
security = HTTPBearer()

# ── Hiva Assistant: persistent, org-branded AI assistants built from uploaded
# SOPs/manuals/protocols (system_prompt + brand_color per org, same doc-RAG
# pipeline as Hivadox) ─────────────────────────────────────────────────────
# Template configurations
TEMPLATE_CONFIGS = {
    ChatbotTemplate.OSUN_LEGACY: {
        "system_prompt": """You are the OHIS Benefits Assistant for Osun State Health Insurance Scheme.
You help citizens understand their health insurance benefits, enrollment process, and covered services.
Always be helpful, accurate, and refer to official OHIS documentation.
If unsure, direct users to contact OHIS directly.""",
        "welcome_message": "Welcome to Osun Health Insurance! How can I help you understand your benefits?",
        "fallback_message": "I don't have specific information about that. Please contact OHIS at 0800-OHIS-HELP or visit ohis.osun.gov.ng",
        "brand_color": "#2563eb",
        "domain_keywords": ["ohis", "osun", "health insurance", "benefits", "enrollment", "coverage"],
    },
    ChatbotTemplate.ZAMFARA_LEGACY: {
        "system_prompt": """You are the Zamfara Health Assistant, providing information about the Zamfara State Health Insurance Scheme and BHCPF integration.
Help users understand their health rights, available services, and how to access care.""",
        "welcome_message": "Sannu! Welcome to Zamfara Health Scheme. How may I assist you today?",
        "fallback_message": "I apologize, I don't have that information. Please contact Zamfara SHIA for assistance.",
        "brand_color": "#059669",
        "domain_keywords": ["zamfara", "bhcpf", "health scheme", "primary healthcare"],
    },
    ChatbotTemplate.IMO_LEGACY: {
        "system_prompt": """You are the ISCHS Assistant for Imo State Health Insurance Scheme.
Provide accurate information about health services, providers, and insurance coverage in Imo State.""",
        "welcome_message": "Welcome to Imo State Health Insurance. How can I assist you?",
        "brand_color": "#dc2626",
        "domain_keywords": ["ischs", "imo", "health insurance", "providers"],
    },
    ChatbotTemplate.KEBBI_LEGACY: {
        "system_prompt": """You are the KEBSCHMA Assistant for Kebbi State Health Insurance.
Help residents understand their health coverage and access healthcare services.""",
        "welcome_message": "Welcome to Kebbi Health Insurance. How can I help you?",
        "brand_color": "#7c3aed",
        "domain_keywords": ["kebschma", "kebbi", "health insurance"],
    },
    ChatbotTemplate.BLANK: {
        "system_prompt": None,
        "welcome_message": "Hello! How can I help you today?",
        "fallback_message": "I don't have information about that. Please contact support.",
        "brand_color": "#2563eb",
        "domain_keywords": [],
    },
}


def _load_public_key() -> Optional[str]:
    """Load the RS256 public key PEM once at module import time."""
    from app.core.config import settings
    try:
        return Path(settings.JWT_PUBLIC_KEY_PATH).read_text()
    except Exception as exc:
        logger.warning("Could not load JWT public key from %s: %s", settings.JWT_PUBLIC_KEY_PATH, exc)
        return None


_PUBLIC_KEY_PEM: Optional[str] = _load_public_key()


async def _resolve_active_user_and_org(payload: dict, db: AsyncSession) -> tuple[User, Organization]:
    """Shared by get_current_agency_user and get_current_agency_individual_user: resolves the
    JWT's `sub` claim to an active User and its `org_id` claim to an active Organization, and
    cross-checks the two are consistent (the user actually belongs to that org).

    This is the enforcement point for member removal: DELETE /agency/users/{id} sets
    is_active=False, and every single authenticated request re-checks that flag here — not just at
    login/refresh — so removal takes effect on the very next API call, not just the next token
    refresh."""
    user_id = uuid.UUID(str(payload["sub"]))
    org_id = uuid.UUID(str(payload["org_id"]))

    user_result = await db.execute(select(User).where(User.id == user_id, User.is_active.is_(True)))
    user = user_result.scalar_one_or_none()
    if not user or user.org_id != org_id:
        raise HTTPException(status_code=401, detail="User not found or inactive")

    org_result = await db.execute(select(Organization).where(Organization.id == org_id, Organization.is_active.is_(True)))
    org = org_result.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=401, detail="Organization not found or inactive")

    return user, org


async def get_current_agency_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db)
) -> Organization:
    """
    Validate bearer token and return organization.

    Auth path priority:
    1. RS256 JWT, resolved through the per-person User table (Hivadox Phase 0) — primary
    2. Legacy UUID bearer token (backward-compat until JWT_UUID_COMPAT_UNTIL) — pre-Phase-0,
       org-level only, no individual user
    3. Raw API key (issued via /organizations/{id}/api-keys — permanent) — org-level only

    Returns the Organization in all three paths (unchanged return type), so every existing
    org-scoped route continues to work unmodified regardless of which of the org's users is
    authenticated — per the explicit product decision that org_admin and org_viewer both get full
    read access to the org's data, differing only in who can manage members/uploads.
    """
    from app.core.config import settings
    token = credentials.credentials

    # --- Path 1: RS256 JWT, per-person ---
    if _PUBLIC_KEY_PEM:
        try:
            payload = pyjwt.decode(
                token,
                _PUBLIC_KEY_PEM,
                algorithms=["RS256"],
                options={"require": ["sub", "org_id", "exp"]},
            )
            _, org = await _resolve_active_user_and_org(payload, db)
            return org
        except pyjwt.exceptions.ExpiredSignatureError:
            raise HTTPException(status_code=401, detail="Token expired")
        except HTTPException:
            raise
        except pyjwt.exceptions.InvalidTokenError:
            pass  # not a JWT — fall through to legacy paths

    # --- Path 2: Legacy UUID bearer (migration window only) ---
    compat_until = datetime.fromisoformat(settings.JWT_UUID_COMPAT_UNTIL).replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) <= compat_until:
        try:
            org_id = uuid.UUID(token)
            result = await db.execute(
                select(Organization).where(
                    Organization.id == org_id,
                    Organization.is_active.is_(True),
                )
            )
            org = result.scalar_one_or_none()
            if org:
                logger.warning(
                    "DEPRECATED: UUID bearer token used for org %s — "
                    "client must migrate to RS256 JWT before %s",
                    org_id, settings.JWT_UUID_COMPAT_UNTIL,
                )
                return org
        except (ValueError, AttributeError):
            pass
    else:
        logger.info("UUID compat window closed (%s) — skipping UUID path", settings.JWT_UUID_COMPAT_UNTIL)

    # --- Path 3: Raw API key ---
    key_hash = hash_api_key(token)
    result = await db.execute(
        select(Organization)
        .join(ApiKey, ApiKey.organization_id == Organization.id)
        .where(
            ApiKey.key_hash == key_hash,
            ApiKey.is_active.is_(True),
            Organization.is_active.is_(True),
        )
    )
    org = result.scalar_one_or_none()
    if org:
        return org

    raise HTTPException(status_code=401, detail="Invalid or expired token")


async def get_current_agency_individual_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Same RS256 verification as get_current_agency_user's Path 1, but returns the individual
    User row rather than the Organization — needed by the per-person endpoints (invite,
    list/remove members, own profile). Only the primary JWT path is supported: the legacy
    UUID-bearer and raw-API-key mechanisms predate per-person accounts and have no User to
    resolve to."""
    if not _PUBLIC_KEY_PEM:
        raise HTTPException(status_code=503, detail="JWT public key not configured.")

    token = credentials.credentials
    try:
        payload = pyjwt.decode(
            token,
            _PUBLIC_KEY_PEM,
            algorithms=["RS256"],
            options={"require": ["sub", "org_id", "exp"]},
        )
    except pyjwt.exceptions.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except pyjwt.exceptions.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

    user, _ = await _resolve_active_user_and_org(payload, db)
    return user


def _issue_tokens_for(user: User, org: Organization) -> AgencyUserResponse:
    """Shared by login / refresh / accept-invite — the one place a per-user token pair gets
    minted, so all three stay in sync."""
    from shared.auth.vault_transit_signer import get_vault_signer
    signer = get_vault_signer()

    access_token = signer.create_access_token(
        user_id=str(user.id),
        org_id=str(org.id),
        org_role=user.role,
        org_name=org.name,
        state_code=org.state_code,
        extra_roles=["phi_reidentify"] if org.can_reidentify_phi else None,
    )
    refresh_token = signer.create_refresh_token(user_id=str(user.id))

    return AgencyUserResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        user_id=user.id,
        display_name=user.display_name,
        org_id=org.id,
        org_name=org.name,
        state_code=org.state_code,
        role=user.role,
        expires_in=3600,
    )


@router.post("/auth/signup", response_model=AgencyUserResponse, status_code=201)
async def agency_signup(
    data: AgencySignupRequest,
    db: AsyncSession = Depends(get_db),
):
    """Public, self-service: creates a brand-new Organization and its first org_admin User in one
    transaction, then logs them straight in. This is the bootstrap path — every other way to gain
    a User row on an org (POST /agency/users/invite) requires an existing org_admin to already
    exist, so a genuinely new org has no other way to get its first account."""
    existing = await db.execute(select(User).where(User.email == data.admin_email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="A user with this email already exists")

    slug = await generate_unique_slug(db, Organization, data.org_name)
    org = Organization(
        name=data.org_name,
        slug=slug,
        state_code=data.state_code.upper(),
        contact_email=data.admin_email,
        is_active=True,
    )
    db.add(org)
    await db.flush()

    user = User(
        org_id=org.id,
        email=data.admin_email,
        display_name=data.admin_display_name,
        password_hash=bcrypt.hashpw(data.admin_password.encode(), bcrypt.gensalt()).decode(),
        role="org_admin",
        is_active=True,
        accepted_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    await db.refresh(org)

    return _issue_tokens_for(user, org)


@router.post("/auth/login", response_model=AgencyUserResponse)
async def agency_login(
    data: AgencyUserLogin,
    db: AsyncSession = Depends(get_db)
):
    """
    Authenticate an individual user (Hivadox Phase 0 — per-person accounts, not the org itself)
    and return RS256 JWT tokens.

    Password is verified with bcrypt. Token is signed by Vault Transit
    (private key never in process memory). The user's role is embedded in the JWT
    and read by Port 8001 to gate access to org-specific resources.
    """
    result = await db.execute(select(User).where(User.email == data.email))
    user = result.scalars().first()

    # Use constant-time comparison to prevent timing oracle — fail with same
    # message whether the user is missing or the password is wrong.
    # _DUMMY_HASH must be a real bcrypt hash so checkpw doesn't raise ValueError.
    _DUMMY_HASH = b"$2b$12$CpUpLUrBnG.ymRyRZicXbO4Xb0ZDRfVH//nAX5ZuuMLFBU3Ravkpm"
    if user and user.password_hash:
        try:
            password_valid = bcrypt.checkpw(data.password.encode(), user.password_hash.encode())
        except Exception:
            password_valid = False
    else:
        bcrypt.checkpw(data.password.encode(), _DUMMY_HASH)  # timing parity
        password_valid = False

    if not user or not user.is_active or not user.password_hash or not password_valid:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    org_result = await db.execute(
        select(Organization).where(Organization.id == user.org_id, Organization.is_active.is_(True))
    )
    org = org_result.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    return _issue_tokens_for(user, org)


class _RefreshRequest(BaseModel):
    refresh_token: str


@router.post("/auth/refresh", response_model=AgencyUserResponse, summary="Redeem a refresh token for a new access token")
async def agency_token_refresh(
    data: _RefreshRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Exchange a valid refresh token for a new access + refresh token pair.

    Validates the RS256 signature and expiry, then re-issues full tokens for
    the associated org.  Returns the same shape as /auth/login.
    On invalid or expired token: 401.
    """
    if not _PUBLIC_KEY_PEM:
        raise HTTPException(status_code=503, detail="JWT public key not configured — cannot verify refresh token.")

    # 1. Verify the refresh token signature + expiry
    try:
        payload = pyjwt.decode(
            data.refresh_token,
            _PUBLIC_KEY_PEM,
            algorithms=["RS256"],
            options={"require": ["sub", "exp", "type"]},
        )
    except pyjwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Refresh token has expired. Please log in again.")
    except pyjwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid refresh token: {exc}")

    # 2. Confirm it is actually a refresh token
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="Token is not a refresh token.")

    # 3. Look up the individual user (refresh tokens are per-user since Phase 0, not per-org)
    user_id = payload["sub"]
    result = await db.execute(select(User).where(User.id == user_id, User.is_active.is_(True)))
    user = result.scalars().first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found or inactive.")

    org_result = await db.execute(
        select(Organization).where(Organization.id == user.org_id, Organization.is_active.is_(True))
    )
    org = org_result.scalars().first()
    if not org:
        raise HTTPException(status_code=401, detail="Organisation not found or inactive.")

    # 4. Re-issue tokens via Vault Transit signer
    try:
        return _issue_tokens_for(user, org)
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Token signing service not available.")


# ---------------------------------------------------------------------------
# Per-person accounts (Hivadox Phase 0) — invite, accept, list, remove, self-profile
# ---------------------------------------------------------------------------

@router.post("/users/invite", response_model=UserInviteResponse, status_code=201)
async def invite_user(
    data: UserInviteRequest,
    current_user: User = Depends(get_current_agency_individual_user),
    db: AsyncSession = Depends(get_db),
):
    """org_admin-only: create an inactive User row and email an accept-invite link via Resend.
    The invitee sets their own password on accept; nothing here ever handles a plaintext password
    for anyone but the invitee themselves."""
    if current_user.role != "org_admin":
        raise HTTPException(status_code=403, detail="Only org_admin can invite team members")

    org_result = await db.execute(select(Organization).where(Organization.id == current_user.org_id))
    org = org_result.scalar_one()

    seat_count = (await db.execute(
        select(func.count(User.id)).where(User.org_id == org.id)
    )).scalar() or 0
    if seat_count >= org.max_users:
        raise HTTPException(status_code=429, detail=f"User seat quota exceeded. Maximum: {org.max_users}")

    existing = await db.execute(select(User).where(User.email == data.email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="A user with this email already exists")

    raw_token = secrets.token_urlsafe(32)
    invite_expires_at = datetime.now(timezone.utc) + timedelta(days=7)

    new_user = User(
        org_id=org.id,
        email=data.email,
        display_name=data.display_name,
        role=data.role,
        is_active=False,
        invited_by=current_user.id,
        invite_token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
        invite_expires_at=invite_expires_at,
        invited_at=datetime.now(timezone.utc),
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    accept_url = f"{settings.FRONTEND_BASE_URL}/accept-invite?token={raw_token}"
    await send_email(
        to=data.email,
        subject=f"You've been invited to join {org.name} on Hivadox",
        html=(
            f"<p>{current_user.display_name or current_user.email} invited you to join "
            f"<b>{org.name}</b> on Hivadox.</p>"
            f'<p><a href="{accept_url}">Accept your invite</a> (expires in 7 days)</p>'
        ),
    )

    return UserInviteResponse(
        user_id=new_user.id, email=new_user.email, role=new_user.role, invite_expires_at=invite_expires_at
    )


@router.post("/users/accept-invite", response_model=AgencyUserResponse)
async def accept_invite(
    data: UserAcceptInviteRequest,
    db: AsyncSession = Depends(get_db),
):
    """Public (no auth) — redeems a raw invite token, sets the invitee's password, activates the
    account, and logs them straight in (same response shape as /auth/login)."""
    token_hash = hashlib.sha256(data.token.encode()).hexdigest()
    result = await db.execute(select(User).where(User.invite_token_hash == token_hash))
    user = result.scalar_one_or_none()

    if (
        not user
        or user.is_active
        or not user.invite_expires_at
        or user.invite_expires_at < datetime.now(timezone.utc)
    ):
        raise HTTPException(status_code=400, detail="Invite link is invalid or has expired")

    user.password_hash = bcrypt.hashpw(data.password.encode(), bcrypt.gensalt()).decode()
    user.is_active = True
    user.accepted_at = datetime.now(timezone.utc)
    user.invite_token_hash = None
    user.invite_expires_at = None
    await db.commit()
    await db.refresh(user)

    org_result = await db.execute(select(Organization).where(Organization.id == user.org_id))
    org = org_result.scalar_one()

    return _issue_tokens_for(user, org)


@router.get("/users", response_model=List[UserSummary])
async def list_users(
    current_user: User = Depends(get_current_agency_individual_user),
    db: AsyncSession = Depends(get_db),
):
    """Any authenticated member can list their org's team — matches the product decision that
    org_viewer gets full read visibility, differing from org_admin only in management rights."""
    result = await db.execute(
        select(User).where(User.org_id == current_user.org_id).order_by(User.created_at)
    )
    return [UserSummary.model_validate(u, from_attributes=True) for u in result.scalars().all()]


@router.delete("/users/{user_id}", status_code=204)
async def remove_user(
    user_id: uuid.UUID,
    current_user: User = Depends(get_current_agency_individual_user),
    db: AsyncSession = Depends(get_db),
):
    """org_admin-only. Sets is_active=False — enforced on every subsequent request by
    _resolve_active_user_and_org, so this takes effect on the removed user's very next API call,
    not just their next login/refresh. Disclosed, real limitation: a still-valid access token
    issued before removal is only re-checked when its bearer makes a NEW request; there is no
    server-side token revocation store in this stack, so a request already "in flight" at the
    instant of removal is not retroactively interrupted."""
    if current_user.role != "org_admin":
        raise HTTPException(status_code=403, detail="Only org_admin can remove team members")
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot remove your own account")

    result = await db.execute(
        select(User).where(User.id == user_id, User.org_id == current_user.org_id)
    )
    target = result.scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    target.is_active = False
    await db.commit()
    return None


@router.patch("/users/me", response_model=UserSummary)
async def update_me(
    data: UserUpdateMeRequest,
    current_user: User = Depends(get_current_agency_individual_user),
    db: AsyncSession = Depends(get_db),
):
    """Any authenticated user, own row only — display name and/or password."""
    if data.display_name is not None:
        current_user.display_name = data.display_name
    if data.password is not None:
        current_user.password_hash = bcrypt.hashpw(data.password.encode(), bcrypt.gensalt()).decode()
    current_user.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(current_user)
    return UserSummary.model_validate(current_user, from_attributes=True)


# ---------------------------------------------------------------------------
# GET /agency/uploads — unified Upload Manager (Hivadox Phase 1)
# ---------------------------------------------------------------------------

_STRUCTURED_STATUS_MAP = {
    "pending_confirmation": "processing",
    "ingesting": "processing",
    "ready": "ready",
    "failed": "failed",
}
_DOCUMENT_STATUS_MAP = {
    "pending": "processing",
    "processing": "processing",
    "ready": "ready",
    "failed": "failed",
    "indexing_partial": "partial",
}


@router.get("/uploads", response_model=List[UnifiedUploadOut])
async def list_uploads(
    org: Organization = Depends(get_current_agency_user),
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
):
    """Aggregates the two genuinely separate upload backends into one view: structured datasets
    (CSV/XLSX/XML, owned by the orchestrator) and RAG documents (PDF/DOCX/TXT, owned by this
    service) — confirmed via research these are cleanly complementary, not overlapping, but had no
    single surface to view together before this. Forwards the caller's own bearer token to the
    orchestrator rather than a separate service credential — see
    app/services/orchestrator_client.py's docstring for why that's safe."""
    doc_rows = (await db.execute(
        select(Document)
        .join(Chatbot, Chatbot.id == Document.chatbot_id)
        .where(Chatbot.organization_id == org.id)
        .order_by(Document.created_at.desc())
    )).scalars().all()

    document_uploads = [
        UnifiedUploadOut(
            upload_id=str(d.id),
            filename=d.filename,
            upload_type="document",
            status=_DOCUMENT_STATUS_MAP.get(d.status.value, d.status.value),
            chunk_count=d.chunk_count,
            created_at=d.created_at,
        )
        for d in doc_rows
    ]

    structured_datasets = await list_structured_datasets(credentials.credentials)

    # The orchestrator only ever hands back the uploader's user id (it never receives a name or
    # email — see OrchestratorDatasetSummary.created_by's docstring); resolve those ids to display
    # names here, since this service is the one that owns the Users table. Scoped to this org so a
    # (theoretically impossible, but not worth trusting blindly) id from another org can't resolve.
    uploader_ids = {d.created_by for d in structured_datasets if d.created_by}
    uploader_names: dict[str, str] = {}
    if uploader_ids:
        try:
            parsed_ids = [uuid.UUID(uid) for uid in uploader_ids]
        except ValueError:
            parsed_ids = []
        if parsed_ids:
            uploader_rows = (await db.execute(
                select(User.id, User.display_name).where(User.org_id == org.id, User.id.in_(parsed_ids))
            )).all()
            uploader_names = {str(user_id): name for user_id, name in uploader_rows}

    structured_uploads = [
        UnifiedUploadOut(
            upload_id=d.dataset_id,
            filename=d.source_filename,
            upload_type="structured",
            status=_STRUCTURED_STATUS_MAP.get(d.status, d.status),
            report_type=d.report_type,
            row_count=d.row_count,
            created_at=d.created_at,
            # Honest fallback to the raw id (never silently dropped) if the uploader isn't a
            # current member of this org anymore — matches this codebase's established
            # never-guess-present-as-fact convention.
            uploaded_by=uploader_names.get(d.created_by, d.created_by),
        )
        for d in structured_datasets
    ]

    combined = document_uploads + structured_uploads
    combined.sort(key=lambda u: u.created_at, reverse=True)
    return combined


@router.post("/chatbots/create", response_model=AgencyChatbotResponse, status_code=201)
async def create_chatbot(
    data: AgencyChatbotCreate,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Create a new Hiva Assistant (persistent, org-branded AI assistant) for the agency."""
    # Check quota
    count_result = await db.execute(
        select(func.count(Chatbot.id))
        .where(
            Chatbot.organization_id == org.id,
            Chatbot.status != ChatbotStatus.ARCHIVED
        )
    )
    current_count = count_result.scalar() or 0
    
    if current_count >= org.max_chatbots:
        raise HTTPException(
            status_code=429,
            detail=f"Chatbot quota exceeded. Maximum: {org.max_chatbots}"
        )
    
    # Generate unique slug
    slug = await generate_unique_slug(db, Chatbot, data.name)
    
    # Apply template configuration
    template_config = TEMPLATE_CONFIGS.get(data.template, TEMPLATE_CONFIGS[ChatbotTemplate.BLANK])
    
    # Merge template with user-provided values
    system_prompt = data.persona.system_prompt or template_config["system_prompt"]
    welcome_message = data.persona.welcome_message or template_config["welcome_message"]
    fallback_message = data.persona.fallback_message or template_config["fallback_message"]
    brand_color = data.persona.brand_color or template_config["brand_color"]
    
    # Merge domain keywords
    keywords = set(template_config.get("domain_keywords", []))
    if data.domain_keywords:
        keywords.update(data.domain_keywords)
    
    # Create chatbot
    chatbot = Chatbot(
        organization_id=org.id,
        name=data.name,
        slug=slug,
        status=ChatbotStatus.DRAFT,
        system_prompt=system_prompt,
        welcome_message=welcome_message,
        fallback_message=fallback_message,
        brand_color=brand_color,
        temperature=data.rag_config.temperature,
        top_k=data.rag_config.top_k,
        min_confidence=data.rag_config.min_confidence,
        enable_citations=data.rag_config.enable_citations,
        enable_grounding=data.rag_config.enable_grounding,
        strict_domain=data.rag_config.strict_domain,
        domain_keywords={"keywords": list(keywords)} if keywords else None,
    )
    
    db.add(chatbot)
    await db.commit()
    await db.refresh(chatbot)
    
    # Build response URLs
    base_url = f"https://api.hiva.chat"
    embed_url = f"{base_url}/c/{org.state_code.lower()}/{slug}"
    widget_code = f'<script src="{base_url}/widget/{org.state_code.lower()}/{slug}.js" async></script>'
    direct_link = f"{base_url}/c/{org.state_code.lower()}/{slug}"
    
    return AgencyChatbotResponse(
        id=chatbot.id,
        name=chatbot.name,
        slug=chatbot.slug,
        status=chatbot.status.value,
        embed_url=embed_url,
        widget_code=widget_code,
        direct_link=direct_link,
        created_at=chatbot.created_at,
    )


@router.get("/chatbots", response_model=PaginatedResponse[ChatbotResponse])
async def list_chatbots(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[ChatbotStatus] = None,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """List all chatbots for the agency."""
    query = select(Chatbot).where(Chatbot.organization_id == org.id)
    count_query = select(func.count(Chatbot.id)).where(Chatbot.organization_id == org.id)
    
    if status:
        query = query.where(Chatbot.status == status)
        count_query = count_query.where(Chatbot.status == status)
    
    total = (await db.execute(count_query)).scalar()
    
    result = await db.execute(
        query.order_by(Chatbot.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    
    chatbots = result.scalars().all()

    # Batch-fetch document counts for all returned chatbots
    doc_counts: dict = {}
    if chatbots:
        chatbot_ids = [c.id for c in chatbots]
        count_rows = await db.execute(
            select(Document.chatbot_id, func.count(Document.id))
            .where(Document.chatbot_id.in_(chatbot_ids))
            .group_by(Document.chatbot_id)
        )
        doc_counts = {row[0]: row[1] for row in count_rows.fetchall()}

    items = [
        ChatbotResponse.model_validate({
            **{c: getattr(cb, c) for c in cb.__table__.columns.keys()},
            "document_count": doc_counts.get(cb.id, 0),
        })
        for cb in chatbots
    ]

    return PaginatedResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/chatbots/{chatbot_id}", response_model=ChatbotResponse)
async def get_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Get chatbot details."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    chatbot = result.scalar_one_or_none()

    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")

    doc_count_result = await db.execute(
        select(func.count(Document.id)).where(Document.chatbot_id == chatbot.id)
    )
    doc_count = doc_count_result.scalar() or 0

    return ChatbotResponse.model_validate({
        **{c: getattr(chatbot, c) for c in chatbot.__table__.columns.keys()},
        "document_count": doc_count,
    })


@router.post("/chatbots/{chatbot_id}/documents/upload", 
             response_model=DocumentUploadResponse, status_code=202)
async def upload_document(
    chatbot_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    title: Optional[str] = Form(None),
    category: str = Form("other"),
    description: Optional[str] = Form(None),
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Upload a document for processing.
    
    Returns immediately with a job ID. Use /documents/{id}/status to check progress.
    """
    # Verify chatbot ownership
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    chatbot = result.scalar_one_or_none()
    
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")
    
    # Read file content
    content = await file.read()
    
    # Validate document
    validator = DocumentValidator()
    validation = await validator.validate(content, file.filename)
    
    if not validation.valid:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Document validation failed",
                "errors": validation.errors,
                "warnings": validation.warnings,
            }
        )
    
    # Save to temp file
    temp_dir = Path(settings.UPLOAD_DIR) / str(org.id)
    temp_dir.mkdir(parents=True, exist_ok=True)
    
    temp_file = temp_dir / f"{validation.file_hash}_{file.filename}"
    with open(temp_file, "wb") as f:
        f.write(content)
    
    # Create document record
    document = Document(
        chatbot_id=chatbot_id,
        filename=file.filename,
        content_type=validation.detected_mime_type or "application/octet-stream",
        file_size=len(content),
        file_hash=validation.file_hash,
        status=DocumentStatus.PROCESSING,
        chunk_count=0,
    )
    db.add(document)
    await db.commit()
    await db.refresh(document)
    
    # Queue processing task
    metadata = {
        "title": title,
        "category": category,
        "description": description,
        "uploaded_from_ip": request.client.host if request.client else None,
    }
    
    job = process_document_task.delay(
        document_id=str(document.id),
        file_path=str(temp_file),
        chatbot_id=str(chatbot_id),
        org_id=str(org.id),
        metadata=metadata
    )
    
    # Estimate processing time (rough heuristic: 1 second per 50KB)
    estimated_seconds = max(10, len(content) // 51200)
    
    return DocumentUploadResponse(
        document_id=document.id,
        status="processing",
        job_id=job.id,
        estimated_time_seconds=min(estimated_seconds, 300),  # Cap at 5 minutes
        message="Document accepted for processing. Use the status endpoint to track progress."
    )


@router.get("/documents/{document_id}/status", response_model=DocumentStatusResponse)
async def get_document_status(
    document_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Get document processing status."""
    result = await db.execute(
        select(Document).where(Document.id == document_id)
    )
    document = result.scalar_one_or_none()
    
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    
    # Verify ownership through chatbot
    chatbot_result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == document.chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    if not chatbot_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Document not found")
    
    # Calculate progress based on status
    progress_map = {
        DocumentStatus.PENDING: 0,
        DocumentStatus.PROCESSING: 50,
        DocumentStatus.READY: 100,
        DocumentStatus.FAILED: 0,
    }
    
    return DocumentStatusResponse(
        document_id=document.id,
        filename=document.filename,
        status=document.status.value,
        progress_percent=progress_map.get(document.status, 0),
        chunk_count=document.chunk_count,
        error_message=document.error_message,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


@router.get("/chatbots/{chatbot_id}/documents", response_model=List[DocumentStatusResponse])
async def list_documents(
    chatbot_id: uuid.UUID,
    status: Optional[str] = None,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """List documents for a chatbot."""
    # Verify ownership
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Chatbot not found")
    
    query = select(Document).where(Document.chatbot_id == chatbot_id)
    
    if status:
        query = query.where(Document.status == status)
    
    result = await db.execute(query.order_by(Document.created_at.desc()))
    documents = result.scalars().all()
    
    return [
        DocumentStatusResponse(
            document_id=doc.id,
            filename=doc.filename,
            status=doc.status.value,
            progress_percent={"pending": 0, "processing": 50, "ready": 100, "failed": 0}.get(doc.status.value, 0),
            chunk_count=doc.chunk_count,
            error_message=doc.error_message,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        )
        for doc in documents
    ]


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete a document and all its embeddings."""
    result = await db.execute(
        select(Document).where(Document.id == document_id)
    )
    document = result.scalar_one_or_none()
    
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    
    # Verify ownership
    chatbot_result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == document.chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    if not chatbot_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Document not found")
    
    # Queue deletion task
    delete_document_task.delay(str(document_id), str(org.id))
    
    return None


@router.get("/chatbots/{chatbot_id}/embed-code", response_model=EmbedCodeResponse)
async def get_embed_code(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Get embed code for a chatbot."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    chatbot = result.scalar_one_or_none()
    
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")
    
    base_url = "https://api.hiva.chat"
    state_code = org.state_code.lower()
    
    iframe_url = f"{base_url}/widget/{state_code}/{chatbot.slug}"
    script_tag = f'<script src="{base_url}/api/v1/widget/{chatbot.slug}/embed.js" async></script>'
    direct_link = f"{base_url}/c/{state_code}/{chatbot.slug}"
    
    return EmbedCodeResponse(
        chatbot_id=chatbot.id,
        chatbot_name=chatbot.name,
        slug=chatbot.slug,
        iframe_url=iframe_url,
        script_tag=script_tag,
        direct_link=direct_link,
    )


@router.post("/chatbots/{chatbot_id}/activate", response_model=ChatbotResponse)
async def activate_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Activate a Hiva Assistant (transition from draft to active)."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    chatbot = result.scalar_one_or_none()
    
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")
    
    if chatbot.status != ChatbotStatus.DRAFT:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot activate chatbot in {chatbot.status.value} status"
        )
    
    # Check if at least one document is ready
    doc_result = await db.execute(
        select(func.count(Document.id))
        .where(
            Document.chatbot_id == chatbot_id,
            Document.status == DocumentStatus.READY
        )
    )
    ready_docs = doc_result.scalar() or 0
    
    if ready_docs == 0:
        raise HTTPException(
            status_code=400,
            detail="At least one document must be processed before activation"
        )
    
    chatbot.status = ChatbotStatus.ACTIVE
    await db.commit()
    await db.refresh(chatbot)
    
    return chatbot


@router.post("/chatbots/{chatbot_id}/pause", response_model=ChatbotResponse)
async def pause_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Pause an active Hiva Assistant."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id
        )
    )
    chatbot = result.scalar_one_or_none()
    
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")
    
    if chatbot.status != ChatbotStatus.ACTIVE:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot pause chatbot in {chatbot.status.value} status"
        )
    
    chatbot.status = ChatbotStatus.PAUSED
    await db.commit()
    await db.refresh(chatbot)
    
    return chatbot


@router.get("/templates")
async def list_templates():
    """List available chatbot templates."""
    return {
        "templates": [
            {
                "id": template.value,
                "name": template.value.replace("_", " ").title(),
                "description": _get_template_description(template),
            }
            for template in ChatbotTemplate
        ]
    }


def _get_template_description(template: ChatbotTemplate) -> str:
    """Get description for a template."""
    descriptions = {
        ChatbotTemplate.BLANK: "Start from scratch with default settings",
        ChatbotTemplate.OSUN_LEGACY: "Based on Osun State's 15-year OHIS experience",
        ChatbotTemplate.ZAMFARA_LEGACY: "Includes BHCPF integration patterns from Zamfara",
        ChatbotTemplate.IMO_LEGACY: "Imo State ISCHS configuration",
        ChatbotTemplate.KEBBI_LEGACY: "Kebbi State KEBSCHMA setup",
    }
    return descriptions.get(template, "Standard configuration")


# ---------------------------------------------------------------------------
# PATCH /agency/chatbots/{chatbot_id}  — update chatbot config
# ---------------------------------------------------------------------------

@router.patch("/chatbots/{chatbot_id}", response_model=ChatbotResponse)
async def update_chatbot(
    chatbot_id: uuid.UUID,
    data: ChatbotUpdateRequest,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Partially update a chatbot's persona and RAG settings."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id,
        )
    )
    chatbot = result.scalar_one_or_none()
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")

    updates = data.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(chatbot, field, value)

    chatbot.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(chatbot)

    doc_count_result = await db.execute(
        select(func.count(Document.id)).where(Document.chatbot_id == chatbot.id)
    )
    doc_count = doc_count_result.scalar() or 0

    return ChatbotResponse.model_validate({
        **{c: getattr(chatbot, c) for c in chatbot.__table__.columns.keys()},
        "document_count": doc_count,
    })


# ---------------------------------------------------------------------------
# GET /agency/chatbots/{chatbot_id}/conversations  — Insights page
# ---------------------------------------------------------------------------

@router.get("/chatbots/{chatbot_id}/conversations", response_model=PaginatedResponse[ConversationSummary])
async def list_agency_conversations(
    chatbot_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    from_date: Optional[datetime] = Query(None, alias="from"),
    to_date: Optional[datetime] = Query(None, alias="to"),
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """List conversations for a chatbot with optional date-range filter."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id,
        )
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Chatbot not found")

    base_filter = [Conversation.chatbot_id == chatbot_id]
    if from_date:
        base_filter.append(Conversation.created_at >= from_date)
    if to_date:
        base_filter.append(Conversation.created_at <= to_date)

    total = (await db.execute(
        select(func.count(Conversation.id)).where(*base_filter)
    )).scalar()

    rows = (await db.execute(
        select(Conversation)
        .where(*base_filter)
        .order_by(Conversation.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )).scalars().all()

    return PaginatedResponse(
        items=[ConversationSummary.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


# ---------------------------------------------------------------------------
# POST /agency/support/tickets  — create a ticket (Support page)
# ---------------------------------------------------------------------------

@router.post("/support/tickets", response_model=SupportTicketResponse, status_code=201)
async def create_support_ticket(
    data: SupportTicketCreate,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Submit a support ticket and persist it to the database."""
    ticket_number = f"TKT-{str(uuid.uuid4())[:8].upper()}"
    priority_enum = TicketPriority(data.priority)

    ticket = SupportTicket(
        ticket_number=ticket_number,
        organization_id=org.id,
        subject=data.subject,
        message=data.message,
        priority=priority_enum,
        status=TicketStatus.OPEN,
    )
    db.add(ticket)
    await db.commit()
    await db.refresh(ticket)

    return SupportTicketResponse(
        ticket_id=ticket.ticket_number,
        subject=ticket.subject,
        priority=ticket.priority.value,
        status=ticket.status.value,
        created_at=ticket.created_at,
        estimated_response_hours=SupportTicket.SLA_HOURS[ticket.priority],
    )


# ---------------------------------------------------------------------------
# GET /agency/support/tickets  — list tickets (Support page history)
# ---------------------------------------------------------------------------

@router.get("/support/tickets", response_model=PaginatedResponse[SupportTicketDetail])
async def list_support_tickets(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[str] = Query(None, description="Filter by status: open, in_progress, resolved, closed"),
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """List all support tickets submitted by this organisation."""
    base_filter = [SupportTicket.organization_id == org.id]
    if status:
        try:
            base_filter.append(SupportTicket.status == TicketStatus(status))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid status value: {status}")

    total = (await db.execute(
        select(func.count(SupportTicket.id)).where(*base_filter)
    )).scalar()

    rows = (await db.execute(
        select(SupportTicket)
        .where(*base_filter)
        .order_by(SupportTicket.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )).scalars().all()

    items = [
        SupportTicketDetail(
            ticket_id=t.ticket_number,
            id=t.id,
            subject=t.subject,
            message=t.message,
            priority=t.priority.value,
            status=t.status.value,
            created_at=t.created_at,
            updated_at=t.updated_at,
            resolved_at=t.resolved_at,
            estimated_response_hours=SupportTicket.SLA_HOURS[t.priority],
        )
        for t in rows
    ]

    return PaginatedResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


# ---------------------------------------------------------------------------
# GET /agency/chatbots/{chatbot_id}/quality-metrics  — Insights > Response Quality
# ---------------------------------------------------------------------------

@router.get("/chatbots/{chatbot_id}/quality-metrics", response_model=QualityMetrics)
async def get_quality_metrics(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Return grounding, hallucination, satisfaction, and session-length metrics."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id,
        )
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Chatbot not found")

    # Grounded / total assistant messages
    grounded_row = (await db.execute(
        select(
            func.count(Message.id).label("total"),
            func.count(Message.id).filter(Message.is_grounded.is_(True)).label("grounded"),
        )
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(
            Conversation.chatbot_id == chatbot_id,
            Message.role == MessageRole.ASSISTANT,
        )
    )).one()

    total_msgs = grounded_row.total or 0
    grounded_msgs = int(grounded_row.grounded or 0)

    grounded_pct = round((grounded_msgs / total_msgs * 100) if total_msgs else 0.0, 1)
    hallucination_rate = round(100.0 - grounded_pct, 1)

    # Average satisfaction rating
    avg_sat_row = (await db.execute(
        select(func.avg(Conversation.satisfaction_rating))
        .where(
            Conversation.chatbot_id == chatbot_id,
            Conversation.satisfaction_rating.isnot(None),
        )
    )).scalar()

    # Average session length
    avg_len_row = (await db.execute(
        select(func.avg(Conversation.message_count))
        .where(Conversation.chatbot_id == chatbot_id)
    )).scalar()

    return QualityMetrics(
        grounded_pct=grounded_pct,
        hallucination_rate=hallucination_rate,
        avg_satisfaction=round(float(avg_sat_row), 2) if avg_sat_row is not None else None,
        avg_session_length_msgs=round(float(avg_len_row), 1) if avg_len_row is not None else 0.0,
    )


# ---------------------------------------------------------------------------
# GET /agency/chatbots/{chatbot_id}/anomalies  — Insights > Behaviour Anomalies
# ---------------------------------------------------------------------------

@router.get("/chatbots/{chatbot_id}/anomalies", response_model=AnomaliesResponse)
async def get_anomalies(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Return flagged sessions, refusal rate, and unusual patterns."""
    result = await db.execute(
        select(Chatbot).where(
            Chatbot.id == chatbot_id,
            Chatbot.organization_id == org.id,
        )
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Chatbot not found")

    # Refusal rate: assistant messages with confidence_level = 'no_answer'
    refusal_row = (await db.execute(
        select(
            func.count(Message.id).label("total"),
            func.count(Message.id).filter(Message.confidence_level == "no_answer").label("refused"),
        )
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(
            Conversation.chatbot_id == chatbot_id,
            Message.role == MessageRole.ASSISTANT,
        )
    )).one()

    total_turns = refusal_row.total or 0
    refused_turns = refusal_row.refused or 0
    refusal_rate = round((refused_turns / total_turns * 100) if total_turns else 0.0, 1)

    # Flagged sessions: conversations where avg confidence_score < 0.35
    flagged_rows = (await db.execute(
        select(
            Conversation.id,
            Conversation.created_at,
            func.avg(Message.confidence_score).label("avg_confidence"),
        )
        .join(Message, Message.conversation_id == Conversation.id)
        .where(
            Conversation.chatbot_id == chatbot_id,
            Message.role == MessageRole.ASSISTANT,
            Message.confidence_score.isnot(None),
        )
        .group_by(Conversation.id, Conversation.created_at)
        .having(func.avg(Message.confidence_score) < 0.35)
        .order_by(Conversation.created_at.desc())
        .limit(50)
    )).all()

    flagged_sessions = [
        FlaggedSession(
            conversation_id=row.id,
            flag_reason=f"Low average confidence ({round(row.avg_confidence, 2)})",
            created_at=row.created_at,
        )
        for row in flagged_rows
    ]

    # Unusual patterns derived from data
    unusual_patterns: List[str] = []
    if refusal_rate > 20:
        unusual_patterns.append(f"High refusal rate ({refusal_rate}%) — knowledge base may have gaps")
    if len(flagged_sessions) > 10:
        unusual_patterns.append(f"{len(flagged_sessions)} low-confidence sessions detected in history")
    if total_turns == 0:
        unusual_patterns.append("No conversations recorded yet")

    return AnomaliesResponse(
        flagged_sessions=flagged_sessions,
        refusal_rate=refusal_rate,
        unusual_patterns=unusual_patterns,
    )


# ===========================================================================
# Agency analytics  —  org-wide, period-based
# ===========================================================================

def _validate_period(period: str) -> int:
    """Parse period string to days; raises HTTPException 400 on bad input."""
    try:
        return parse_period(period)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid period '{period}'. Must be one of: {VALID_PERIODS}",
        )


# ---------------------------------------------------------------------------
# GET /agency/analytics/summary
# ---------------------------------------------------------------------------

@router.get("/analytics/summary", response_model=AnalyticsSummaryResponse)
async def agency_analytics_summary(
    period: str = Query("30d", description="7d | 30d | 90d | 1y"),
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Org-wide KPI summary with period-over-period change indicators.

    - `change_response_time_ms` is an absolute delta (negative = got faster).
    - `change_satisfaction_pct` is in percentage points, not relative %.
    """
    days = _validate_period(period)
    data = await get_org_summary(db, org.id, days)
    return AnalyticsSummaryResponse(**data)


# ---------------------------------------------------------------------------
# GET /agency/analytics/top-queries
# ---------------------------------------------------------------------------

@router.get("/analytics/top-queries", response_model=List[TopQueryItem])
async def agency_top_queries(
    period: str = Query("7d", description="7d | 30d | 90d | 1y"),
    limit: int = Query(10, ge=1, le=50),
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Most frequent user queries in the period, each tagged with a category."""
    days = _validate_period(period)
    rows = await get_top_queries(db, org.id, days, limit)
    return [TopQueryItem(**r) for r in rows]


# ---------------------------------------------------------------------------
# GET /agency/analytics/intent-distribution
# ---------------------------------------------------------------------------

@router.get("/analytics/intent-distribution", response_model=List[IntentItem])
async def agency_intent_distribution(
    period: str = Query("7d", description="7d | 30d | 90d | 1y"),
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """Distribution of user intents across all chatbots in the period."""
    days = _validate_period(period)
    rows = await get_intent_distribution(db, org.id, days)
    return [IntentItem(**r) for r in rows]


# ---------------------------------------------------------------------------
# GET /agency/analytics/hourly-activity
# ---------------------------------------------------------------------------

@router.get("/analytics/hourly-activity", response_model=List[HourlyActivityItem])
async def agency_hourly_activity(
    period: str = Query("7d", description="7d | 30d | 90d | 1y"),
    org: Organization = Depends(get_current_agency_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Total conversation starts bucketed by UTC hour-of-day over the period.
    Always returns exactly 24 entries (00:00 … 23:00).
    """
    days = _validate_period(period)
    rows = await get_hourly_activity(db, org.id, days)
    return [HourlyActivityItem(**r) for r in rows]
