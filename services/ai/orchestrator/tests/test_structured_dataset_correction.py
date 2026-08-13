"""
Real Postgres exercise of `data.correct_upload_classification` (ADR-011 fast-follow) — uploads a
real dataset via the real upload route (so it starts out exactly as a live upload would), then
proves: (1) a passthrough column can be tightened and its stored rows are actually re-transformed,
not just relabeled, (2) a column that already left passthrough (generalized/redacted/pseudonymized)
is rejected with an explanation rather than a silent no-op or a best-effort guess, (3) cross-tenant
and unknown-column/dataset access are rejected.
"""

import asyncio
import io
import uuid

import pytest
from sqlalchemy import delete, select

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.data_uploads import upload_tabular_dataset
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.core.phi_vault_database import phi_vault_session
from app.fabric.adapters import PostgresAuditSink
from app.fabric.host import CapabilityHost
from app.fabric.structured_dataset_correction import CorrectUploadClassificationCapability
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from app.repositories.tenant_repo import TenantRepository
from fastapi import UploadFile
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, InvalidCapabilityInput
from shared.fabric.registry import CapabilityRegistry


def _upload_file(content: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(content), filename="claims.csv")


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
    registry.register(CorrectUploadClassificationCapability())
    return CapabilityHost(registry=registry, audit_sink=PostgresAuditSink(session), events=NullEventPublisher())


async def _upload(org_id: str, csv_bytes: bytes) -> str:
    # Upload is asynchronous (data_uploads.py's module docstring) — rows/columns aren't fully
    # transformed/persisted until the background task finishes, and every test here reads them
    # directly right after calling this, so it must wait for that task to complete first.
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        result = await upload_tabular_dataset(file=_upload_file(csv_bytes), display_name="Claims Batch", user=admin, db=db)
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)
    return result.dataset_id


async def test_tightening_a_passthrough_column_re_transforms_stored_rows(org_id):
    # "patient_notes" isn't a known column-name hint, so it's classified non_identifying/passthrough
    # by default — exactly the "we forgot to protect this" case this capability exists to fix.
    csv_bytes = (
        b"diagnosis_code,patient_notes\n"
        b"A09,Called about billing - reach at amina.bello@example.com\n"
        b"J18,Refill request - reach at yusuf.ibrahim@example.com\n"
    )
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        column = await session.get(StructuredDatasetColumn, (uuid.UUID(dataset_id), "patient_notes"))
        assert column.transform_strategy == "passthrough"

        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        result = await host.invoke(
            "data.correct_upload_classification",
            CapabilityRequest(
                payload={
                    "dataset_id": dataset_id,
                    "column_name": "patient_notes",
                    "new_classification": "free_text",
                    "new_transform_strategy": "redact",
                }
            ),
            ctx,
        )

    assert result.success is True
    assert result.output["rows_updated"] == 2
    assert result.output["previous_classification"] == "non_identifying"
    assert result.output["previous_transform_strategy"] == "passthrough"

    async with async_session() as session:
        column = await session.get(StructuredDatasetColumn, (uuid.UUID(dataset_id), "patient_notes"))
        assert column.classification == "free_text"
        assert column.transform_strategy == "redact"

        rows = (
            await session.execute(
                select(StructuredDatasetRow)
                .where(StructuredDatasetRow.dataset_id == uuid.UUID(dataset_id))
                .order_by(StructuredDatasetRow.row_index)
            )
        ).scalars().all()
        # Redaction really ran against the stored rows — the embedded email is gone, not just
        # relabeled (redact_free_text's regex backstop matches email/phone/NIN/BVN/date shapes,
        # not general prose — see its own docstring for that honest, disclosed scope).
        assert "amina.bello@example.com" not in rows[0].row_data["patient_notes"]
        assert "yusuf.ibrahim@example.com" not in rows[1].row_data["patient_notes"]
        # diagnosis_code (a different column) is untouched.
        assert rows[0].row_data["diagnosis_code"] == "A09"


async def test_tightening_to_pseudonymize_produces_real_reversible_tokens(org_id):
    csv_bytes = b"internal_ref,diagnosis_code\nCLM-001,A09\nCLM-002,J18\n"
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        result = await host.invoke(
            "data.correct_upload_classification",
            CapabilityRequest(
                payload={
                    "dataset_id": dataset_id,
                    "column_name": "internal_ref",
                    "new_classification": "direct_identifier",
                    "new_transform_strategy": "pseudonymize",
                }
            ),
            ctx,
        )
    assert result.success is True

    async with async_session() as session:
        rows = (
            await session.execute(
                select(StructuredDatasetRow)
                .where(StructuredDatasetRow.dataset_id == uuid.UUID(dataset_id))
                .order_by(StructuredDatasetRow.row_index)
            )
        ).scalars().all()
        assert rows[0].row_data["internal_ref"].startswith("phi_tok_")
        assert rows[0].row_data["internal_ref"] != "CLM-001"


async def test_retightening_many_rows_to_pseudonymize_fetches_the_tenant_key_exactly_once(org_id, monkeypatch):
    """Same per-request key-caching fix as data_uploads.py, applied to the re-transform loop this
    capability runs when tightening an existing column to PSEUDONYMIZE — without it, correcting a
    column on a large dataset would re-fetch (and, with Vault configured, re-unwrap) the tenant key
    once per row, the identical scaling problem that made a real large upload never complete."""
    import app.fabric.structured_dataset_correction as correction_module

    # "documentation_minutes" is numeric and matches no identifying hint, so it ingests as
    # non_identifying/passthrough via the 2026-08-07 numeric-UNCLASSIFIED override (proven in
    # test_data_uploads.py) — a column name reliably starting in passthrough today, unlike
    # "internal_ref"/"patient_notes" above, which this same suite already knows (pre-existing,
    # unrelated to this fix) no longer do.
    csv_bytes = ("documentation_minutes,diagnosis_code\n" + "".join(f"{i},A09\n" for i in range(5))).encode()
    dataset_id = await _upload(org_id, csv_bytes)

    call_count = 0
    real_get_or_create = correction_module.get_or_create_tenant_keys

    async def _counting_get_or_create(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return await real_get_or_create(*args, **kwargs)

    monkeypatch.setattr(correction_module, "get_or_create_tenant_keys", _counting_get_or_create)

    async with async_session() as session:
        column = await session.get(StructuredDatasetColumn, (uuid.UUID(dataset_id), "documentation_minutes"))
        assert column.transform_strategy == "passthrough"

        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        result = await host.invoke(
            "data.correct_upload_classification",
            CapabilityRequest(
                payload={
                    "dataset_id": dataset_id,
                    "column_name": "documentation_minutes",
                    "new_classification": "direct_identifier",
                    "new_transform_strategy": "pseudonymize",
                }
            ),
            ctx,
        )

    assert result.success is True
    assert result.output["rows_updated"] == 5
    assert call_count == 1


async def test_retightening_calls_pseudonymize_batch_exactly_once_not_once_per_row(org_id, monkeypatch):
    """The actual scaling fix, not just the key-caching one above: pseudonymize_batch() must be
    called exactly once for the whole re-transform, regardless of how many rows the dataset has."""
    import app.fabric.structured_dataset_correction as correction_module

    csv_bytes = (
        "documentation_minutes,diagnosis_code\n" + "".join(f"{i % 4},A09\n" for i in range(20))
    ).encode()
    dataset_id = await _upload(org_id, csv_bytes)

    call_count = 0
    real_batch = correction_module.pseudonymize_batch

    async def _counting_batch(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return await real_batch(*args, **kwargs)

    monkeypatch.setattr(correction_module, "pseudonymize_batch", _counting_batch)

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        result = await host.invoke(
            "data.correct_upload_classification",
            CapabilityRequest(
                payload={
                    "dataset_id": dataset_id,
                    "column_name": "documentation_minutes",
                    "new_classification": "direct_identifier",
                    "new_transform_strategy": "pseudonymize",
                }
            ),
            ctx,
        )

    assert result.success is True
    assert result.output["rows_updated"] == 20
    assert call_count == 1

    async with async_session() as session:
        rows = (
            await session.execute(
                select(StructuredDatasetRow)
                .where(StructuredDatasetRow.dataset_id == uuid.UUID(dataset_id))
                .order_by(StructuredDatasetRow.row_index)
            )
        ).scalars().all()
    # Dedup held: "0" appears at row_index 0, 4, 8, ... and must always resolve to the same token.
    assert rows[0].row_data["documentation_minutes"] == rows[4].row_data["documentation_minutes"]
    assert rows[0].row_data["documentation_minutes"] != rows[1].row_data["documentation_minutes"]


async def test_correcting_an_already_transformed_column_is_rejected(org_id):
    # "dob" is a known quasi-identifier hint -> generalize_date at upload time, so its stored values
    # are already generalized, not the raw originals.
    csv_bytes = b"dob,diagnosis_code\n1990-05-01,A09\n"
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        column = await session.get(StructuredDatasetColumn, (uuid.UUID(dataset_id), "dob"))
        assert column.transform_strategy == "generalize_date"

        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        with pytest.raises(InvalidCapabilityInput, match="generalize_date"):
            await host.invoke(
                "data.correct_upload_classification",
                CapabilityRequest(
                    payload={
                        "dataset_id": dataset_id,
                        "column_name": "dob",
                        "new_classification": "non_identifying",
                        "new_transform_strategy": "passthrough",
                    }
                ),
                ctx,
            )


async def test_unknown_column_is_rejected(org_id):
    csv_bytes = b"diagnosis_code\nA09\n"
    dataset_id = await _upload(org_id, csv_bytes)

    async with async_session() as session:
        host = _build_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"])
        with pytest.raises(InvalidCapabilityInput):
            await host.invoke(
                "data.correct_upload_classification",
                CapabilityRequest(
                    payload={
                        "dataset_id": dataset_id,
                        "column_name": "does_not_exist",
                        "new_classification": "non_identifying",
                        "new_transform_strategy": "passthrough",
                    }
                ),
                ctx,
            )


async def test_cross_tenant_dataset_is_rejected(org_id):
    csv_bytes = b"patient_notes\nsomething\n"
    dataset_id = await _upload(org_id, csv_bytes)

    other_org = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(other_org)
        await session.commit()

    try:
        async with async_session() as session:
            host = _build_host(session)
            ctx = CapabilityContext(tenant_id=other_org, user_id="intruder", roles=["org_admin"])
            with pytest.raises(InvalidCapabilityInput):
                await host.invoke(
                    "data.correct_upload_classification",
                    CapabilityRequest(
                        payload={
                            "dataset_id": dataset_id,
                            "column_name": "patient_notes",
                            "new_classification": "free_text",
                            "new_transform_strategy": "redact",
                        }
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
