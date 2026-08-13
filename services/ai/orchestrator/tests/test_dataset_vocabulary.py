"""
Real Postgres exercise of the Hivadox `src` schema vocabulary — Task 2 of the dashboard build.
Uploads two DIFFERENTLY-SHAPED real datasets (Epic Signal-style: "department" + a provider-name
column; a synthetic DHIS2-style: "ward" + indicator columns) through the real upload route, proving
the vocabulary binding is genuinely shape-agnostic, not hardcoded to one source's column names.
Also proves the PHI-safety validation directly (not just via LLM behavior, which isn't fully
controllable in a live-LLM test) and exercises the correction capability.
"""

import asyncio
import io
import uuid

import pytest
from sqlalchemy import delete, select

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.data_uploads import get_dataset_schema, get_tabular_dataset, upload_tabular_dataset
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.core.phi_taxonomy import is_safe_grouping_column
from app.core.phi_vault_database import phi_vault_session
from app.fabric.adapters import PostgresAuditSink
from app.fabric.dataset_vocabulary_correction import CorrectDatasetVocabularyCapability
from app.fabric.host import CapabilityHost
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from fastapi import UploadFile
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, InvalidCapabilityInput
from shared.fabric.registry import CapabilityRegistry


def _upload_file(content: bytes, filename: str = "upload.csv") -> UploadFile:
    return UploadFile(file=io.BytesIO(content), filename=filename)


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


async def _upload(org_id: str, csv_bytes: bytes) -> "object":
    # Upload is asynchronous (data_uploads.py's module docstring) — src/vocabulary is
    # LLM-suggested in the background, so this waits for that task and returns the fully-populated
    # result, matching this suite's own established "one call gives back the ready dataset" shape.
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        initial = await upload_tabular_dataset(file=_upload_file(csv_bytes), display_name="Batch", user=admin, db=db)
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)
    async with async_session() as db:
        return await get_tabular_dataset(dataset_id=initial.dataset_id, user=admin, db=db)


# ---------------------------------------------------------------------------
# PHI-safety validation — a direct unit test, not dependent on live LLM output
# ---------------------------------------------------------------------------

def test_provider_identifier_column_is_never_accepted_as_org_unit():
    assert is_safe_grouping_column("provider_identifier", "pseudonymize") is False


def test_direct_identifier_column_is_never_accepted_as_org_unit():
    assert is_safe_grouping_column("direct_identifier", "pseudonymize") is False


def test_unclassified_column_is_never_accepted_as_org_unit():
    assert is_safe_grouping_column("unclassified", "pseudonymize") is False


def test_non_identifying_column_is_accepted_as_org_unit():
    assert is_safe_grouping_column("non_identifying", "passthrough") is True


def test_geography_generalized_quasi_identifier_is_accepted_as_org_unit():
    # The "ward" nuance: classified quasi_identifier, not non_identifying, but its generalized
    # value is still a usable grouping label for single-token values (see phi_transforms.py's
    # generalize_geography — only coarsens comma-separated addresses, passes a bare "Ward 4"
    # through unchanged) — this is the whole reason a DHIS2-shaped dataset's org-unit column
    # doesn't get silently excluded.
    assert is_safe_grouping_column("quasi_identifier", "generalize_geography") is True


def test_dob_style_quasi_identifier_is_not_accepted_as_org_unit():
    # Same classification as the ward case, different strategy — must NOT be accepted just because
    # the classification matches; the strategy has to be geography, specifically.
    assert is_safe_grouping_column("quasi_identifier", "generalize_date") is False


# ---------------------------------------------------------------------------
# Epic Signal-shaped upload
# ---------------------------------------------------------------------------

async def test_epic_signal_shaped_dataset_binds_department_as_org_unit(org_id):
    csv_bytes = (
        b"department,provider_name,documentation_minutes,rvu_per_encounter\n"
        b"Cardiology,Dr. Amina Bello,42,3.1\n"
        b"Cardiology,Dr. Yusuf Ibrahim,38,2.9\n"
        b"Oncology,Dr. Chidi Okafor,51,3.4\n"
    )
    result = await _upload(org_id, csv_bytes)

    assert result.src.org_unit_column == "department"
    assert result.src.org_unit_level_label  # non-empty — exact LLM wording not pinned
    assert "documentation_minutes" in result.src.metrics
    assert "rvu_per_encounter" in result.src.metrics
    # A provider-identifier column is never eligible as the org-unit dimension, even though the
    # LLM only ever saw its NAME, not its (tokenized) values.
    assert result.src.org_unit_column != "provider_name"

    # GET .../schema returns the identical, persisted vocabulary — not recomputed live.
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    async with async_session() as db:
        schema = await get_dataset_schema(dataset_id=result.dataset_id, user=admin, db=db)
    assert schema.src == result.src


# ---------------------------------------------------------------------------
# Synthetic DHIS2-shaped upload — the "ward" nuance, end to end
# ---------------------------------------------------------------------------

async def test_dhis2_shaped_dataset_binds_ward_as_org_unit_despite_geography_classification(org_id):
    csv_bytes = (
        b"ward,anc_first_visit_count,penta3_coverage_pct\n"
        b"Maternity Ward,120,88.5\n"
        b"Maternity Ward,98,91.2\n"
        b"Surgical Ward,45,76.0\n"
    )
    result = await _upload(org_id, csv_bytes)

    by_name = {c.column_name: c for c in result.columns}
    assert by_name["ward"].classification == "quasi_identifier"
    assert by_name["ward"].transform_strategy == "generalize_geography"
    # Despite that classification, the value itself survived ungeneralized (single-token, no comma)
    # — confirming the "ward" nuance in practice, not just in theory.
    assert result.sample_rows[0]["ward"] == "Maternity Ward"

    # And the vocabulary binding accepted it as the org-unit dimension anyway.
    assert result.src.org_unit_column == "ward"
    assert "anc_first_visit_count" in result.src.metrics
    assert "penta3_coverage_pct" in result.src.metrics


# ---------------------------------------------------------------------------
# Correction capability
# ---------------------------------------------------------------------------

def _build_host(session) -> CapabilityHost:
    registry = CapabilityRegistry()
    registry.register(CorrectDatasetVocabularyCapability())
    return CapabilityHost(registry=registry, audit_sink=PostgresAuditSink(session), events=NullEventPublisher())


async def test_correction_rejects_an_unsafe_org_unit_column(org_id):
    csv_bytes = b"department,provider_name,documentation_minutes\nCardiology,Dr. Bello,42\n"
    result = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        with pytest.raises(InvalidCapabilityInput, match="provider_identifier"):
            await host.invoke(
                "data.correct_dataset_vocabulary",
                CapabilityRequest(payload={"dataset_id": result.dataset_id, "org_unit_column": "provider_name"}),
                ctx,
            )


async def test_correction_updates_display_name_and_unit(org_id):
    csv_bytes = b"department,documentation_minutes\nCardiology,42\n"
    result = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        out = await host.invoke(
            "data.correct_dataset_vocabulary",
            CapabilityRequest(
                payload={
                    "dataset_id": result.dataset_id,
                    "columns": [
                        {"column_name": "documentation_minutes", "display_name": "Doc Time", "unit": "min"},
                    ],
                }
            ),
            ctx,
        )
    assert out.success is True
    assert out.output["columns_updated"] == 1

    async with async_session() as session:
        column = await session.get(StructuredDatasetColumn, (uuid.UUID(result.dataset_id), "documentation_minutes"))
        assert column.semantic_label == "Doc Time"
        assert column.unit == "min"


async def test_correction_clears_org_unit_column(org_id):
    csv_bytes = b"department,documentation_minutes\nCardiology,42\n"
    result = await _upload(org_id, csv_bytes)
    assert result.src.org_unit_column == "department"

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        out = await host.invoke(
            "data.correct_dataset_vocabulary",
            CapabilityRequest(payload={"dataset_id": result.dataset_id, "clear_org_unit_column": True}),
            ctx,
        )
    assert out.output["org_unit_column"] is None

    async with async_session() as session:
        dataset = await session.get(StructuredDataset, uuid.UUID(result.dataset_id))
        assert dataset.org_unit_column is None
