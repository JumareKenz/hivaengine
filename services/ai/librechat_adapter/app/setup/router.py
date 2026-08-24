"""Self-service 'Connect your HIVA product' endpoints — see this repo's plan doc for the
full architecture. Every account/connection call here requires a `setup_token` (proof the
caller verified an email via /otp/request + /otp/verify) before touching the two admin-level
secrets (PLATFORM_MASTER_KEY, PLATFORM_ADMIN_KEY) that create real orgs and mint real API keys.
"""

from __future__ import annotations

import secrets
import string

import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app.config import settings
from app.setup import otp, store
from app.setup.schemas import (
    AccountIn,
    AccountOut,
    ConnectionOut,
    Dhis2ConnectionIn,
    HivadoxChatbotIn,
    HivadoxChatbotOut,
    HivaLinkConnectionIn,
    HivaTraceConnectionIn,
    OtpRequestIn,
    OtpVerifyIn,
    OtpVerifyOut,
    TokenIn,
    TokenOut,
)

router = APIRouter(prefix="/v1/setup", tags=["setup"])

# The real public gateway an external app can actually reach (confirmed against
# /etc/nginx/sites-enabled/api.hiva.chat.conf: /api/v2/platform passes the client's own
# X-API-Key through unmodified; admin-api.hiva.chat's /api/v2/ does NOT — it overwrites
# X-API-Key with a fixed internal key, so that domain would silently ignore a customer's
# own key). curl_example fields must point here, never at the internal
# ADMIN_CHAT_BASE_URL/CHATBOT_PLATFORM_BASE_URL host.docker.internal addresses this service
# calls internally, which aren't reachable from outside this box at all.
PUBLIC_API_BASE = "https://api.hiva.chat"


def _resolve_email(setup_token: str) -> str:
    try:
        return otp.resolve_setup_token(setup_token)
    except otp.InvalidSetupToken as exc:
        raise HTTPException(status_code=401, detail=str(exc))


def _random_password() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(24))


# ── Email verification ────────────────────────────────────────────────────────

@router.post("/otp/request")
async def request_otp(body: OtpRequestIn):
    code = otp.generate_and_store_otp(body.email)
    await otp.send_otp_email(body.email, code)
    return {"message": "Verification code sent. Check your email."}


@router.post("/otp/verify", response_model=OtpVerifyOut)
async def verify_otp(body: OtpVerifyIn):
    if not otp.verify_otp(body.email, body.code):
        raise HTTPException(status_code=401, detail="Invalid or expired code")
    return OtpVerifyOut(setup_token=otp.issue_setup_token(body.email))


@router.post("/token", response_model=TokenOut)
async def issue_token(body: TokenIn):
    """No OTP: this whole /v1/setup router is only reachable on the private Docker network
    (never through a public nginx vhost — confirmed, no vhost references port 8500), and
    every call into it from LibreChat already passed api/server/routes/hiva.js's
    requireJwtAuth. That Express layer is the only caller expected to hit this path, sending
    the already-authenticated LibreChat session's own email — re-verifying it by OTP would be
    proving something already proven at login, not an extra safeguard."""
    return TokenOut(setup_token=otp.issue_setup_token(body.email))


# ── Account provisioning ──────────────────────────────────────────────────────

@router.post("/account/admin_chat", response_model=AccountOut)
async def create_admin_chat_account(body: AccountIn):
    """Provisions the account HivaLink and DHIS2 Intelligence share."""
    _resolve_email(body.setup_token)
    if not settings.PLATFORM_MASTER_KEY:
        raise HTTPException(status_code=503, detail="Setup is not configured on this server")

    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{settings.ADMIN_CHAT_BASE_URL}/api/v2/platform/orgs",
            headers={"X-Master-Key": settings.PLATFORM_MASTER_KEY},
            json={"org_name": body.org_name, "tier": "trial", "contact_email": _resolve_email(body.setup_token)},
        )
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not create account: {resp.text}")
    data = resp.json()

    if settings.INTERNAL_BRIDGE_SECRET and settings.SETUP_STARTER_HIU > 0:
        # hiu_balances/hiu_transactions live in chatbot_platform regardless of which service
        # issued the org_id (see app/models/hiu.py's own docstring: org_id is a plain string,
        # not an FK, precisely so admin_chat-issued orgs like this one can be put on a plan
        # too). A resetting daily allowance, not a one-time credit — see set_daily_allowance()
        # and HiuBalance.daily_allowance's docstring for why free and paid billing are
        # mutually exclusive rather than stacked.
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            await client.post(
                f"{settings.CHATBOT_PLATFORM_BASE_URL}/internal/hiu/daily-allowance",
                headers={"X-Internal-Secret": settings.INTERNAL_BRIDGE_SECRET},
                json={"org_id": data["org_id"], "amount": settings.SETUP_STARTER_HIU},
            )

    return AccountOut(
        org_id=data["org_id"],
        api_key=data["api_key_raw"],
        usage_note="This one API key works for both HivaLink and DHIS2 Intelligence.",
    )


@router.post("/account/chatbot_platform", response_model=AccountOut)
async def create_chatbot_platform_account(body: AccountIn):
    """Provisions the account Hiva Assistant/Hivadox and HivaTrace share. Also creates a
    matching agency-portal login (random server-generated password, never returned to the
    caller) so /hivatrace/connection can obtain a JWT later without a second signup step."""
    email = _resolve_email(body.setup_token)
    if not settings.PLATFORM_ADMIN_KEY:
        raise HTTPException(status_code=503, detail="Setup is not configured on this server")

    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        org_resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/organizations",
            headers={"X-Platform-Key": settings.PLATFORM_ADMIN_KEY},
            # state_code is required (min 2 chars) by chatbot_platform's own Organization
            # schema — "NG" is a placeholder (editable later; self-service signup has no real
            # state to offer here), not a real value.
            json={"name": body.org_name, "state_code": "NG", "contact_email": email, "max_chatbots": 5},
        )
    if org_resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not create account: {org_resp.text}")
    org = org_resp.json()

    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        key_resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/organizations/{org['id']}/api-keys",
            headers={"X-Platform-Key": settings.PLATFORM_ADMIN_KEY},
            json={"label": "self-service-setup", "scope": ["chatbots", "documents", "vetting"]},
        )
    if key_resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not issue API key: {key_resp.text}")
    api_key = key_resp.json()["raw_key"]

    if settings.INTERNAL_BRIDGE_SECRET and settings.SETUP_STARTER_HIU > 0:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            await client.post(
                f"{settings.CHATBOT_PLATFORM_BASE_URL}/internal/hiu/daily-allowance",
                headers={"X-Internal-Secret": settings.INTERNAL_BRIDGE_SECRET},
                json={"org_id": org["id"], "amount": settings.SETUP_STARTER_HIU},
            )

    agency_password = _random_password()
    if settings.INTERNAL_BRIDGE_SECRET:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            login_resp = await client.post(
                f"{settings.CHATBOT_PLATFORM_BASE_URL}/internal/agency/ensure-login",
                headers={"X-Internal-Secret": settings.INTERNAL_BRIDGE_SECRET},
                json={
                    "org_id": org["id"],
                    "email": email,
                    "password": agency_password,
                    "display_name": body.org_name,
                },
            )
        if login_resp.status_code < 400:
            store.remember_agency_password(org["id"], agency_password)

    return AccountOut(
        org_id=org["id"],
        api_key=api_key,
        usage_note="This one API key and org_id work for Hiva Assistant/Hivadox and HivaTrace.",
    )


# ── HivaLink ───────────────────────────────────────────────────────────────────

@router.post("/hivalink/connection", response_model=ConnectionOut)
async def connect_hivalink(body: HivaLinkConnectionIn):
    _resolve_email(body.setup_token)
    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{settings.ADMIN_CHAT_BASE_URL}/api/v2/platform/connections",
            headers={"X-API-Key": body.api_key},
            json={
                "display_name": body.display_name,
                "db_type": body.db_type,
                "host": body.host,
                "port": body.port,
                "database_name": body.database_name,
                "username": body.username,
                "password": body.password,
                "ssl_mode": body.ssl_mode,
                "is_primary": True,
            },
        )
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not register connection: {resp.text}")
    data = resp.json()
    return ConnectionOut(
        connection_id=data["connection_id"],
        status=data["status"],
        usage_note="Pick 'HivaLink' from the model dropdown in ask.hiva.chat, or query it directly from your own app.",
        curl_example=(
            f"curl -X POST {PUBLIC_API_BASE}/api/v2/platform/query "
            f"-H 'X-API-Key: {body.api_key}' -H 'Content-Type: application/json' "
            "-d '{\"query\": \"How many records do we have?\"}'"
        ),
    )


# ── DHIS2 Intelligence ──────────────────────────────────────────────────────────

@router.post("/dhis2/connection", response_model=ConnectionOut)
async def connect_dhis2(body: Dhis2ConnectionIn):
    _resolve_email(body.setup_token)
    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{settings.ADMIN_CHAT_BASE_URL}/api/v1/portal/connection/dhis2",
            headers={"X-API-Key": body.api_key},
            json={"display_name": body.display_name, "dhis2_url": body.dhis2_url, "username": body.username, "password": body.password},
        )
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not register DHIS2 connection: {resp.text}")
    data = resp.json()
    return ConnectionOut(
        connection_id=data["id"],
        status=data["status"],
        usage_note="Pick 'DHIS2 Intelligence' from the model dropdown in ask.hiva.chat, or query it directly from your own app.",
        curl_example=(
            f"curl -X POST {PUBLIC_API_BASE}/api/v1/portal/chat/query "
            f"-H 'X-API-Key: {body.api_key}' -H 'Content-Type: application/json' "
            f"-d '{{\"connection_id\": \"{data['id']}\", \"query\": \"What data is available?\"}}'"
        ),
    )


# ── Hiva Assistant / Hivadox ─────────────────────────────────────────────────────

@router.post("/hivadox/chatbot", response_model=HivadoxChatbotOut)
async def create_hivadox_chatbot(body: HivadoxChatbotIn):
    _resolve_email(body.setup_token)
    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        create_resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/chatbots",
            headers={"X-API-Key": body.api_key},
            json={
                "name": body.name,
                # ChatbotCreate has no "description" field — system_prompt is the real field
                # for free-text context (confirmed against the live schema; a silently-dropped
                # unknown field was the actual bug the first version of this endpoint shipped
                # with, since chatbot_platform ignores unrecognized JSON keys rather than
                # rejecting them).
                "system_prompt": body.description,
                # Every chatbot defaults to agent_mode="auto" (chatbot_platform's own default),
                # which includes clinical-intake heuristics meant for health-worker assistants
                # like MediChat — a generic self-service FAQ/onboarding bot got misrouted into
                # that flow ("I need more information to proceed" instead of a real answer) when
                # this wasn't set. force_passive is the real, documented alternative for a plain
                # grounded-QA bot with no clinical intake behavior.
                "agent_mode": "force_passive",
            },
        )
    if create_resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not create chatbot: {create_resp.text}")
    chatbot = create_resp.json()

    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/chatbots/{chatbot['id']}/activate",
            headers={"X-API-Key": body.api_key},
        )

    return HivadoxChatbotOut(
        chatbot_id=chatbot["id"],
        slug=chatbot["slug"],
        public_chat_url=f"{PUBLIC_API_BASE}/api/v1/chat/{chatbot['slug']}",
    )


@router.post("/hivadox/documents", response_model=ConnectionOut)
async def upload_hivadox_document(
    setup_token: str = Form(...),
    api_key: str = Form(...),
    chatbot_id: str = Form(...),
    file: UploadFile = File(...),
):
    _resolve_email(setup_token)
    file_bytes = await file.read()
    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/chatbots/{chatbot_id}/documents",
            headers={"X-API-Key": api_key},
            files={"file": (file.filename, file_bytes, file.content_type)},
        )
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not upload document: {resp.text}")
    data = resp.json()
    return ConnectionOut(
        connection_id=data["id"],
        status=data["status"],
        usage_note="Pick 'Hiva Assistant' from the model dropdown in ask.hiva.chat, or chat with it directly from your own app (no API key needed for the chat itself).",
        curl_example=(
            f"curl -X POST {PUBLIC_API_BASE}/api/v1/chat/<your-chatbot-slug> "
            "-H 'Content-Type: application/json' -d '{\"message\": \"What does this document say?\"}'"
        ),
    )


# ── HivaTrace ────────────────────────────────────────────────────────────────────

@router.post("/hivatrace/connection", response_model=ConnectionOut)
async def connect_hivatrace(body: HivaTraceConnectionIn):
    _resolve_email(body.setup_token)
    password = store.get_agency_password(body.org_id)
    if not password:
        raise HTTPException(
            status_code=409,
            detail="No agency login found for this account — create a chatbot_platform account first.",
        )

    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        login_resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/agency/auth/login",
            json={"email": _resolve_email(body.setup_token), "password": password},
        )
    if login_resp.status_code >= 400:
        raise HTTPException(status_code=502, detail="Could not authenticate for HivaTrace connection setup")
    jwt = login_resp.json()["access_token"]

    async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{settings.CHATBOT_PLATFORM_BASE_URL}/api/v1/agency/connections",
            headers={"Authorization": f"Bearer {jwt}"},
            json={
                "display_name": body.display_name,
                "db_type": body.db_type,
                "purpose": "vetting",
                "host": body.host,
                "port": body.port,
                "database_name": body.database_name,
                "username": body.username,
                "password": body.password,
                "ssl_mode": body.ssl_mode,
                "is_primary": True,
            },
        )
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Could not register HivaTrace connection: {resp.text}")
    data = resp.json()
    connection = data.get("connection", data)
    return ConnectionOut(
        connection_id=connection["id"],
        status=connection["status"],
        usage_note="HivaTrace isn't reachable from chat — call its API directly with your API key.",
        curl_example=(
            f"curl {PUBLIC_API_BASE}/api/v1/vetting/claims?since=2025-01-01 "
            f"-H 'X-API-Key: {body.api_key}'"
        ),
    )
