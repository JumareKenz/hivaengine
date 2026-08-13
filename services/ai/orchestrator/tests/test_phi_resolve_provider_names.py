"""
Real Postgres exercise of `data.resolve_provider_names` (HIVA Connect migration) — uploads a real
dataset via the real upload route (so a "Provider Name" column is genuinely classified
provider_identifier + pseudonymized exactly as production would), then proves: (1) a
provider_identifier column mints a real, correctly-scoped ticket, (2) any other classification is
refused outright — this capability can never become a second way to resolve a patient identifier,
(3) cross-tenant/unknown dataset/column access is rejected, matching the rest of this codebase's
convention.
"""

import asyncio
import io
import uuid

import jwt
import pytest
from fastapi import UploadFile
from sqlalchemy import delete, select

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.data_uploads import upload_tabular_dataset
from app.core.config import settings
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.core.phi_vault_database import phi_vault_session
from app.fabric.adapters import PostgresAuditSink
from app.fabric.host import CapabilityHost
from app.fabric.phi_resolve_provider_names import ResolveProviderNamesCapability
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from app.repositories.tenant_repo import TenantRepository
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, InvalidCapabilityInput
from shared.fabric.registry import CapabilityRegistry


def _decode_ticket(ticket: str) -> dict:
    public_key = open("/opt/hiva/keys/phi-ticket-public.pem").read()
    return jwt.decode(ticket, public_key, algorithms=["RS256"], issuer=settings.PHI_TICKET_ISSUER)


def _upload_file(content: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(content), filename="epic_signal_physician_efficiency.csv")


@pytest.fixture
async def org_id():
    org = f"test-org-{uuid.uuid4()}"
    yield org

    async with async_session() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.chatbot_platform_org_id == org))
        ).scalar_one_or_none()
        if tenant is not None:
            dataset_ids_subq = select(StructuredDataset.dataset_id).where(StructuredDataset.tenant_id == tenant.tenant_id)
            await session.execute(delete(StructuredDatasetRow).where(StructuredDatasetRow.dataset_id.in_(dataset_ids_subq)))
            await session.execute(delete(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id.in_(dataset_ids_subq)))
            await session.execute(delete(StructuredDataset).where(StructuredDataset.tenant_id == tenant.tenant_id))
            await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant.tenant_id))
        await session.commit()

    if tenant is not None:
        async with phi_vault_session() as session:
            await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant.tenant_id))
            await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant.tenant_id))
            await session.commit()


def _build_host(session) -> CapabilityHost:
    registry = CapabilityRegistry()
    registry.register(ResolveProviderNamesCapability())
    return CapabilityHost(registry=registry, audit_sink=PostgresAuditSink(session), events=NullEventPublisher())


async def _upload(org_id: str, csv_bytes: bytes) -> str:
    # Upload is asynchronous (data_uploads.py's module docstring) — rows aren't transformed/
    # persisted until the background task finishes, and this test reads them directly, so it must
    # wait for that task rather than just the initial "ingesting" response.
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        result = await upload_tabular_dataset(
            file=_upload_file(csv_bytes), display_name="Physician Efficiency", user=admin, db=db
        )
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)
    return result.dataset_id


async def test_provider_identifier_column_mints_a_real_ticket(org_id):
    csv_bytes = b"Provider Name,department,cost\nDr. Amaka Nguyen,Cardiology,500\n"
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        rows = (
            await session.execute(
                select(StructuredDatasetRow).where(StructuredDatasetRow.dataset_id == uuid.UUID(dataset_id))
            )
        ).scalars().all()
    token = rows[0].row_data["Provider Name"]
    assert token.startswith("phi_tok_")  # confirms the fixture actually pseudonymized, not a no-op

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="viewer-1", roles=["org_viewer"])
        result = await host.invoke(
            "data.resolve_provider_names",
            CapabilityRequest(
                payload={"dataset_id": dataset_id, "column_name": "Provider Name", "tokens": [token]}
            ),
            ctx,
        )

    assert result.success is True
    assert result.output["resolve_url"].endswith("/resolve")
    claims = _decode_ticket(result.output["ticket"])
    assert claims["type"] == "phi_resolve_ticket"
    assert claims["tokens"] == [token]
    assert claims["purpose"] == "resolve_provider_names"

    # Real bug found live (M&E field-test simulation, 2026-08-09): this output has no natural-
    # language field, so capability_agent.py's generic LLM summarizer had nothing but a JWT string
    # and a URL to narrate from — it guessed wrong and told the user the name "does not include
    # the provider's name," reading as a refusal even though the ticket had just been minted.
    # `answer` is deterministic (code-authored, not LLM-narrated) precisely so this can never
    # happen again — every fact in it is already fully known at mint time.
    assert result.output["answer"]
    assert "ticket" in result.output["answer"].lower()
    assert "minute" in result.output["answer"]  # matches both "1 minute" and "N minutes"


async def test_non_provider_identifier_column_is_refused(org_id):
    # "department" -> non_identifying/passthrough; not eligible for this capability at all, even
    # though a caller could technically hand it a real-looking token string.
    csv_bytes = b"Provider Name,department,cost\nDr. Amaka Nguyen,Cardiology,500\n"
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="viewer-1", roles=["org_viewer"])
        with pytest.raises(InvalidCapabilityInput, match="not 'provider_identifier'"):
            await host.invoke(
                "data.resolve_provider_names",
                CapabilityRequest(
                    payload={"dataset_id": dataset_id, "column_name": "department", "tokens": ["Cardiology"]}
                ),
                ctx,
            )


async def test_direct_identifier_column_is_refused_not_silently_allowed(org_id):
    """The exact scenario this capability exists to prevent: a caller pointing it at a patient
    identifier column instead of a provider one. Must refuse, not quietly resolve."""
    csv_bytes = b"name,Provider Name,cost\nAmina Bello,Dr. Amaka Nguyen,500\n"
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        rows = (
            await session.execute(
                select(StructuredDatasetRow).where(StructuredDatasetRow.dataset_id == uuid.UUID(dataset_id))
            )
        ).scalars().all()
    patient_token = rows[0].row_data["name"]

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="viewer-1", roles=["org_viewer"])
        with pytest.raises(InvalidCapabilityInput, match="not 'provider_identifier'"):
            await host.invoke(
                "data.resolve_provider_names",
                CapabilityRequest(
                    payload={"dataset_id": dataset_id, "column_name": "name", "tokens": [patient_token]}
                ),
                ctx,
            )


async def test_unknown_dataset_is_rejected(org_id):
    # Register the tenant first (via a real upload) — resolve_internal_tenant_id is read-only, so
    # an org that's never done anything else would hit PermissionDenied before this capability's
    # own "does not exist" check ever runs, same reasoning as the cross-tenant test below.
    await _upload(org_id, b"Provider Name,cost\nDr. Amaka Nguyen,500\n")

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="viewer-1", roles=["org_viewer"])
        with pytest.raises(InvalidCapabilityInput, match="does not exist"):
            await host.invoke(
                "data.resolve_provider_names",
                CapabilityRequest(
                    payload={
                        "dataset_id": str(uuid.uuid4()),
                        "column_name": "Provider Name",
                        "tokens": ["phi_tok_whatever"],
                    }
                ),
                ctx,
            )


async def test_cross_tenant_dataset_access_is_rejected(org_id):
    csv_bytes = b"Provider Name,cost\nDr. Amaka Nguyen,500\n"
    dataset_id = await _upload(org_id, csv_bytes)

    # resolve_internal_tenant_id is read-only (never creates a tenant row as a side effect —
    # app/fabric/adapters.py's own docstring), so an org that's never done anything else resolves
    # to None and hits PermissionDenied before this capability's own cross-tenant check ever runs.
    # Registering `other_org` first, same as test_structured_dataset_correction.py's identical
    # cross-tenant test, is what actually exercises THIS capability's own "does not exist" check
    # rather than the earlier, unrelated one.
    other_org = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(other_org)
        await session.commit()

    try:
        async with async_session() as session:
            host = _build_host(session)
            ctx = CapabilityContext(tenant_id=other_org, user_id="intruder", roles=["org_viewer"])
            with pytest.raises(InvalidCapabilityInput, match="does not exist"):
                await host.invoke(
                    "data.resolve_provider_names",
                    CapabilityRequest(
                        payload={"dataset_id": dataset_id, "column_name": "Provider Name", "tokens": ["phi_tok_x"]}
                    ),
                    ctx,
                )
    finally:
        async with async_session() as session:
            other_tenant = (
                await session.execute(select(Tenant).where(Tenant.chatbot_platform_org_id == other_org))
            ).scalar_one_or_none()
            if other_tenant is not None:
                await session.execute(delete(Tenant).where(Tenant.tenant_id == other_tenant.tenant_id))
                await session.commit()


def test_descriptor_description_names_the_natural_user_phrasing_that_should_route_here():
    """Real gap found live (M&E field-test simulation, 2026-08-09): a user asking "can you name
    the actual providers, not just their IDs" got a flat "I can't" — the planner never even
    considered this capability as a candidate, reasoning straight from "the data has only tokens"
    to "no real name is reachable," without weighing the one real, authorized path that exists for
    exactly this request. The planner drafts both the capability choice AND its arguments from one
    LLM call reading each candidate's own `description` (see _capability_selection.py) — so the
    fix is sharpening what this capability says it does, not new plumbing. This test only proves
    the fixed wording ships; the actual planner-selection behavior is LLM-driven and was verified
    live, the same way every other fix this session was."""
    description = ResolveProviderNamesCapability.descriptor.description
    assert "who is this provider" in description
    assert "real name" in description
    assert "not a flat refusal" in description


async def test_answer_wording_is_grammatically_correct_at_the_real_default_ticket_ttl(org_id):
    """Caught while fixing the deterministic-answer bug above, before it shipped: naive integer
    division (expires_in_seconds // 60) against this environment's REAL default TTL
    (settings.PHI_TICKET_TTL_SECONDS = 60) produces "1 minutes", not "1 minute". Asserts against
    the actual configured setting, not a hardcoded 60, so this stays honest if the default TTL is
    ever retuned."""
    csv_bytes = b"Provider Name,department\nDr. Amaka Nguyen,Cardiology\n"
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        rows = (
            await session.execute(
                select(StructuredDatasetRow).where(StructuredDatasetRow.dataset_id == uuid.UUID(dataset_id))
            )
        ).scalars().all()
    token = rows[0].row_data["Provider Name"]

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="viewer-1", roles=["org_viewer"])
        result = await host.invoke(
            "data.resolve_provider_names",
            CapabilityRequest(payload={"dataset_id": dataset_id, "column_name": "Provider Name", "tokens": [token]}),
            ctx,
        )

    expected_minutes = max(1, settings.PHI_TICKET_TTL_SECONDS // 60)
    expected_word = "minute" if expected_minutes == 1 else "minutes"
    assert f"{expected_minutes} {expected_word}" in result.output["answer"]
    assert "1 minutes" not in result.output["answer"]  # the exact grammar bug this test guards against
