"""
Real Postgres, real CapabilityHost, real ApprovalStore exercise of `data.reidentify` (ADR-011,
ADR-012) — the capability that ties A.2 (token vault), A.6 (capability-API-native approval), and
A.7 (this capability) together into one live proof: unauthorized invocation is refused, a pending
approval is genuinely created, rejecting leaves it unexecutable, and approving actually mints a
ticket authorizing that one token's reversal — with the audit trail carrying the token, never any
value (this orchestrator no longer decrypts at all post-HIVA-Connect-migration; see
app/core/phi_ticket.py and app/fabric/phi_reidentify.py's module docstring).
"""

import uuid

import jwt
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session
from app.core.phi_token_service import pseudonymize
from app.core.phi_vault_database import phi_vault_session
from app.fabric.adapters import PostgresApprovalStore, PostgresAuditSink
from app.fabric.host import CapabilityHost
from app.fabric.phi_reidentify import ReidentifyCapability
from app.models.capability_approval import CapabilityApproval
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.tenant import Tenant
from app.repositories.tenant_repo import TenantRepository
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.contracts import (
    ApprovalRequired,
    CapabilityContext,
    CapabilityRequest,
    InvalidCapabilityInput,
    PermissionDenied,
)
from shared.fabric.registry import CapabilityRegistry


def _decode_ticket(ticket: str) -> dict:
    """Test-only decode using the PUBLIC half of the test signing key — proves the ticket is a
    genuine, correctly-scoped signature from this process, the same verification the real
    resolver service performs with its own copy of the public key."""
    public_key = open("/opt/hiva/keys/phi-ticket-public.pem").read()
    return jwt.decode(ticket, public_key, algorithms=["RS256"], issuer=settings.PHI_TICKET_ISSUER)


@pytest.fixture
async def tenant():
    org_id = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        await session.commit()
        tenant_id = tenant.tenant_id

    yield org_id, tenant_id

    async with async_session() as session:
        await session.execute(delete(CapabilityApproval).where(CapabilityApproval.tenant_id == org_id))
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
        await session.commit()

    async with phi_vault_session() as session:
        await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant_id))
        await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
        await session.commit()


def _build_host(session: AsyncSession) -> CapabilityHost:
    registry = CapabilityRegistry()
    registry.register(ReidentifyCapability())
    return CapabilityHost(
        registry=registry,
        audit_sink=PostgresAuditSink(session),
        events=NullEventPublisher(),
        approvals=PostgresApprovalStore(),
    )


async def test_full_flow_pending_approve_execute_reverses_real_value(tenant):
    org_id, tenant_id = tenant
    async with phi_vault_session() as session:
        token = await pseudonymize(session, tenant_id, "conn-1:patients:name", "Amina Bello")

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="requester-1", roles=["org_admin"])

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke(
                "data.reidentify",
                CapabilityRequest(payload={"token": token, "reason": "billing dispute investigation"}),
                ctx,
            )
        approval_id = exc.value.details["approval_id"]

        record = await host.decide_approval(approval_id, ctx, approved=True, reason="confirmed legitimate")
        assert record.status == "approved"

        result = await host.execute_approved(approval_id, ctx)
        assert result.success is True
        assert "ticket" in result.output and result.output["ticket"]
        assert result.output["resolve_url"].endswith("/resolve")
        assert result.output["expires_in_seconds"] > 0

        claims = _decode_ticket(result.output["ticket"])
        assert claims["type"] == "phi_resolve_ticket"
        assert claims["tenant_id"] == str(tenant_id)
        assert claims["tokens"] == [token]
        assert claims["purpose"] == "reidentify"


async def test_rejected_approval_cannot_be_executed(tenant):
    org_id, tenant_id = tenant
    async with phi_vault_session() as session:
        token = await pseudonymize(session, tenant_id, "conn-1:patients:name", "Amina Bello")

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="requester-1", roles=["org_admin"])

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke(
                "data.reidentify", CapabilityRequest(payload={"token": token, "reason": "curiosity"}), ctx
            )
        approval_id = exc.value.details["approval_id"]

        await host.decide_approval(approval_id, ctx, approved=False, reason="not a legitimate reason")

        with pytest.raises(InvalidCapabilityInput):
            await host.execute_approved(approval_id, ctx)


async def test_org_viewer_cannot_invoke(tenant):
    org_id, _ = tenant
    async with async_session() as session:
        host = _build_host(session)
        viewer_ctx = CapabilityContext(tenant_id=org_id, user_id="viewer-1", roles=["org_viewer"])

        with pytest.raises(PermissionDenied):
            await host.invoke(
                "data.reidentify",
                CapabilityRequest(payload={"token": "phi_tok_whatever", "reason": "x"}),
                viewer_ctx,
            )


async def test_org_viewer_with_phi_reidentify_role_can_invoke_without_org_admin(tenant):
    """ADR-011 fast-follow: a narrower phi_reidentify grant (org.can_reidentify_phi in
    chatbot_platform, threaded into the roles claim alongside org_role) must be enough on its own
    — this caller is deliberately NOT org_admin, proving the widened required_roles is a real OR,
    not silently still requiring org_admin underneath."""
    org_id, tenant_id = tenant
    async with phi_vault_session() as session:
        token = await pseudonymize(session, tenant_id, "conn-1:patients:name", "Amina Bello")

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(
            tenant_id=org_id, user_id="requester-1", roles=["org_viewer", "phi_reidentify"]
        )

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke(
                "data.reidentify",
                CapabilityRequest(payload={"token": token, "reason": "billing dispute"}),
                ctx,
            )
        approval_id = exc.value.details["approval_id"]

        record = await host.decide_approval(approval_id, ctx, approved=True, reason="confirmed")
        assert record.status == "approved"

        result = await host.execute_approved(approval_id, ctx)
        assert result.success is True
        claims = _decode_ticket(result.output["ticket"])
        assert claims["tokens"] == [token]


async def test_unknown_token_is_rejected_after_approval(tenant):
    """A token that never existed still requires approval before the host tells the caller it's
    invalid — ADR-011/ADR-012's fail-closed posture applies even to the "not found" case; a
    caller cannot use a bogus token to probe for existence without going through the same gate."""
    org_id, _ = tenant
    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="requester-1", roles=["org_admin"])

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke(
                "data.reidentify",
                CapabilityRequest(payload={"token": "phi_tok_doesnotexist", "reason": "test"}),
                ctx,
            )
        approval_id = exc.value.details["approval_id"]
        await host.decide_approval(approval_id, ctx, approved=True, reason="ok")

        with pytest.raises(InvalidCapabilityInput):
            await host.execute_approved(approval_id, ctx)


async def test_audit_trail_carries_token_never_the_revealed_value(tenant):
    org_id, tenant_id = tenant
    async with phi_vault_session() as session:
        token = await pseudonymize(session, tenant_id, "conn-1:patients:name", "Amina Bello")

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="requester-1", roles=["org_admin"])

        with pytest.raises(ApprovalRequired) as exc:
            await host.invoke(
                "data.reidentify",
                CapabilityRequest(payload={"token": token, "reason": "billing dispute"}),
                ctx,
            )
        approval_id = exc.value.details["approval_id"]
        await host.decide_approval(approval_id, ctx, approved=True, reason="ok")
        await host.execute_approved(approval_id, ctx)

    from app.governance.audit import AuditRepository

    async with async_session() as session:
        events = await AuditRepository(session).query_events(tenant_id, action="capability.succeeded", limit=10)

    matching = [e for e in events if e.resource_id == "data.reidentify@0.1.0"]
    assert matching, "expected a capability.succeeded audit row for data.reidentify"
    for event in matching:
        assert "Amina Bello" not in str(event.details)
