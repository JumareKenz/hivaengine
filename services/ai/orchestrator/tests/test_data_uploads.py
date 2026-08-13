"""
Real Postgres exercise of POST /api/v2/data/uploads (Phase B) — calls the route function directly
with a real UploadFile/UserContext/session, matching this suite's established convention of
testing at the function level rather than through an HTTP TestClient. Proves the full pipeline:
parse -> classify -> transform (reusing Phase A's real functions) -> persist, end to end.
"""

import asyncio
import io
import uuid

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import delete, select

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.data_uploads import get_tabular_dataset, list_tabular_datasets, upload_tabular_dataset
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.core.phi_vault_database import phi_vault_session
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from app.repositories.tenant_repo import TenantRepository


def _upload_file(content: bytes, filename: str = "patients.csv") -> UploadFile:
    return UploadFile(file=io.BytesIO(content), filename=filename)


async def _upload_and_wait(csv_bytes: bytes, display_name: str, user: UserContext, filename: str = "patients.csv"):
    """Upload is asynchronous (data_uploads.py's module docstring): POST returns immediately with
    status="ingesting" and empty sample_rows/warnings/src. Waits for the real background task to
    finish, then returns the fully-populated result via GET — matching this suite's own established
    "one call gives back the ready dataset" shape for every test that needs more than the immediate
    columns/row_count (both already real in the sync response, see UploadDatasetOut's docstring)."""
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        initial = await upload_tabular_dataset(
            file=_upload_file(csv_bytes, filename), display_name=display_name, user=user, db=db
        )
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)
    async with async_session() as db:
        return await get_tabular_dataset(dataset_id=initial.dataset_id, user=user, db=db)


@pytest.fixture
async def org_id():
    org = f"test-org-{uuid.uuid4()}"
    yield org

    async with async_session() as session:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.chatbot_platform_org_id == org))
        ).scalar_one_or_none()
        if tenant is not None:
            await session.execute(
                delete(StructuredDatasetRow).where(
                    StructuredDatasetRow.dataset_id.in_(
                        select(StructuredDataset.dataset_id).where(StructuredDataset.tenant_id == tenant.tenant_id)
                    )
                )
            )
            await session.execute(
                delete(StructuredDatasetColumn).where(
                    StructuredDatasetColumn.dataset_id.in_(
                        select(StructuredDataset.dataset_id).where(StructuredDataset.tenant_id == tenant.tenant_id)
                    )
                )
            )
            await session.execute(delete(StructuredDataset).where(StructuredDataset.tenant_id == tenant.tenant_id))
            await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant.tenant_id))
        await session.commit()

    if tenant is not None:
        async with phi_vault_session() as session:
            await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant.tenant_id))
            await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant.tenant_id))
            await session.commit()


async def test_upload_parses_classifies_transforms_and_persists(org_id):
    csv_bytes = b"name,nin,dob,diagnosis_code\nAmina Bello,12345678901,1990-03-03,A09\nYusuf Ibrahim,10987654321,1985-12-25,J18\n"
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])

    result = await _upload_and_wait(csv_bytes, "Patient Roster", user)

    assert result.status == "ready"
    assert result.row_count == 2
    by_name = {c.column_name: c for c in result.columns}
    assert by_name["name"].classification == "direct_identifier"
    assert by_name["nin"].classification == "direct_identifier"
    assert by_name["dob"].classification == "quasi_identifier"
    assert by_name["diagnosis_code"].classification == "non_identifying"

    # Real transformation happened, not just classified-and-passed-through:
    sample = result.sample_rows[0]
    assert sample["name"].startswith("phi_tok_")
    assert sample["dob"] == "1990"  # generalized to birth year
    assert sample["diagnosis_code"] == "A09"  # non-identifying passes through unchanged

    # Real persistence: rows are actually in structured_dataset_rows, already de-identified.
    async with async_session() as session:
        rows = (
            await session.execute(
                select(StructuredDatasetRow).where(
                    StructuredDatasetRow.dataset_id == uuid.UUID(result.dataset_id)
                )
            )
        ).scalars().all()
    assert len(rows) == 2
    stored_names = {r.row_data["name"] for r in rows}
    assert "Amina Bello" not in stored_names
    assert "Yusuf Ibrahim" not in stored_names


async def test_unclassified_numeric_column_is_treated_as_non_identifying(org_id):
    # "documentation_minutes" matches no hint list at all — before the 2026-08-07 override this
    # fell to the fail-closed UNCLASSIFIED/PSEUDONYMIZE default, which broke numeric aggregation
    # for the Hivadox dashboard entirely (every metric value became an opaque, unaggregatable
    # phi_tok_... string). This proves the narrow, disclosed fix: a numeric column that matched
    # nothing is now treated as a measurement, not an identifier.
    csv_bytes = b"documentation_minutes\n42\n"
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Metrics", user, filename="metrics.csv")
    column = result.columns[0]
    assert column.classification == "non_identifying"
    assert column.transform_strategy == "passthrough"
    assert result.sample_rows[0]["documentation_minutes"] == "42"  # real value, not a phi_tok_ token


async def test_mixed_precision_numeric_column_is_treated_as_non_identifying(org_id):
    """Real bug found live on a real ~150k-row Epic Signal upload: a long-format metrics column
    with both integer-shaped ("5") and float-shaped ("42.57") values in it — genuinely numeric
    throughout — used to infer as "string" (csv_ingestion.py's old strict-one-shape check), which
    meant it missed the numeric-UNCLASSIFIED-is-PASSTHROUGH override entirely and got needlessly
    pseudonymized. Must now be recognized as numeric end to end: inferred_type "float", classified
    non_identifying/passthrough, and its real values persisted (not phi_tok_ tokens)."""
    csv_bytes = b"value\n5\n42.566644\n0.161073826\n149\n"
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Metrics", user, filename="metrics.csv")
    column = result.columns[0]
    assert column.inferred_type == "float"
    assert column.classification == "non_identifying"
    assert column.transform_strategy == "passthrough"
    assert result.sample_rows[0]["value"] == "5"
    assert result.sample_rows[1]["value"] == "42.566644"


async def test_metric_name_column_is_treated_as_non_identifying(org_id):
    """Real usability gap found live: "Metric" (a long-format dataset's column naming WHICH
    measurement a row is about — e.g. "Time in In Basket per Day") is a string column matching no
    prior hint, so it fell to the fail-closed UNCLASSIFIED/PSEUDONYMIZE default — meaning no
    dashboard card, chat answer, or report could ever say which metric a number belonged to. Must
    now pass through as the real metric name, not a phi_tok_ token."""
    csv_bytes = b"metric,value\nTime in In Basket per Day,42.5\nOrders with Team Contributions,7\n"
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Metrics", user, filename="metrics.csv")
    by_name = {c.column_name: c for c in result.columns}
    assert by_name["metric"].classification == "non_identifying"
    assert by_name["metric"].transform_strategy == "passthrough"
    assert result.sample_rows[0]["metric"] == "Time in In Basket per Day"
    assert result.sample_rows[1]["metric"] == "Orders with Team Contributions"


async def test_reporting_period_dates_are_treated_as_non_identifying(org_id):
    """Real bug found live via M&E field-test simulation: "Reporting Period Start/End Date" (the
    aggregate report file's own temporal scope, identical across every row, tied to no individual
    patient) matched no prior hint and fell to the fail-closed UNCLASSIFIED/PSEUDONYMIZE default —
    meaning a basic, safe question like "what time period does this data cover" was unanswerable,
    since the resulting phi_tok_... value can never be interpreted as a date by anyone. Distinct
    from QUASI_DATE_COLUMN_HINTS (dob/admission_date/discharge_date), which really are per-patient
    event dates and correctly stay generalized, not passed through raw."""
    csv_bytes = (
        b"reporting_period_start_date,reporting_period_end_date,value\n"
        b"12/1/2024,12/28/2024,42.5\n"
    )
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Metrics", user, filename="metrics.csv")
    by_name = {c.column_name: c for c in result.columns}
    assert by_name["reporting_period_start_date"].classification == "non_identifying"
    assert by_name["reporting_period_start_date"].transform_strategy == "passthrough"
    assert by_name["reporting_period_end_date"].classification == "non_identifying"
    assert by_name["reporting_period_end_date"].transform_strategy == "passthrough"
    assert result.sample_rows[0]["reporting_period_start_date"] == "12/1/2024"
    assert result.sample_rows[0]["reporting_period_end_date"] == "12/28/2024"


async def test_admission_date_is_not_swept_into_the_reporting_period_override(org_id):
    """The boundary this fix must never cross: "admission_date" is a real per-patient event date
    (QUASI_DATE_COLUMN_HINTS) and must stay generalized to birth-year-style precision, not become
    passthrough just because it's date-shaped — only the REPORT's own temporal-scope columns are
    safe to pass through raw."""
    csv_bytes = b"admission_date,reporting_period_start_date\n1990-05-01,12/1/2024\n"
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Metrics", user, filename="metrics.csv")
    by_name = {c.column_name: c for c in result.columns}
    assert by_name["admission_date"].classification == "quasi_identifier"
    assert by_name["admission_date"].transform_strategy == "generalize_date"
    assert result.sample_rows[0]["admission_date"] == "1990"  # generalized, not raw
    assert by_name["reporting_period_start_date"].transform_strategy == "passthrough"
    assert result.sample_rows[0]["reporting_period_start_date"] == "12/1/2024"  # raw, unaffected


async def test_quasi_identifier_numeric_column_is_not_swept_into_the_unclassified_override(org_id):
    # The boundary the 2026-08-07 override must never cross: "age" is numeric AND resolves via a
    # real, positive hint match (QUASI_AGE_COLUMN_HINTS) to QUASI_IDENTIFIER/GENERALIZE_AGE, not
    # UNCLASSIFIED — so it must be completely unaffected by the new numeric-UNCLASSIFIED override,
    # which only ever touches the "matched nothing" case. Verified two ways: the classification
    # metadata itself (robust regardless of the actual value), and a value old enough (95) that
    # generalize_age's real transform is observable (collapses to "90+") — proving the transform
    # actually ran, not just that the label says so.
    csv_bytes = b"age,documentation_minutes\n95,42\n"
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Metrics", user, filename="metrics.csv")
    by_name = {c.column_name: c for c in result.columns}
    assert by_name["age"].classification == "quasi_identifier"
    assert by_name["age"].transform_strategy == "generalize_age"
    assert result.sample_rows[0]["age"] == "90+"  # generalize_age's real transform, not passthrough
    # The sibling numeric column on the same upload IS covered by the new override, for contrast.
    assert by_name["documentation_minutes"].classification == "non_identifying"


async def test_many_pseudonymize_cells_fetch_the_tenant_key_exactly_once(org_id, monkeypatch):
    """The upload-hang fix: before this, get_or_create_tenant_keys() (and, when Vault is
    configured, a real Vault Transit unwrap) ran once per PSEUDONYMIZE cell — for a dataset with
    several identifying columns and many rows, that's a call count in the hundreds of thousands,
    which is what made a real ~150k-row upload never complete. Spies on the real function (letting
    it run for real, not replacing its behavior) to prove the call count is now a small constant —
    once for the whole upload — not proportional to rows x identifying columns."""
    call_count = 0
    real_get_or_create = data_uploads_module.get_or_create_tenant_keys

    async def _counting_get_or_create(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return await real_get_or_create(*args, **kwargs)

    monkeypatch.setattr(data_uploads_module, "get_or_create_tenant_keys", _counting_get_or_create)

    # 3 rows x 2 identifying columns (name, nin) = 6 PSEUDONYMIZE cells — the old design would have
    # fetched the tenant key 6 times; the fix must fetch it exactly once regardless of cell count.
    csv_bytes = (
        b"name,nin,diagnosis_code\n"
        b"Amina Bello,12345678901,A09\n"
        b"Yusuf Ibrahim,10987654321,J18\n"
        b"Amina Bello,12345678901,R51\n"  # repeated identifying values — dedup must still hold too
    )
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Patient Roster", user)

    assert call_count == 1
    assert result.row_count == 3
    # Correctness wasn't sacrificed for the optimization: dedup across the shared-key path still
    # holds (same raw value -> same token, even in row 1 and row 3).
    assert result.sample_rows[0]["name"] == result.sample_rows[2]["name"]
    assert result.sample_rows[0]["name"] != "Amina Bello"


async def test_pseudonymize_batch_called_once_per_column_not_once_per_row(org_id, monkeypatch):
    """The actual scaling fix beyond key caching: with 30 rows across 2 PSEUDONYMIZE columns, the
    old per-cell pseudonymize() call pattern (even with a shared key) would still have made 60
    sequential round trips to the PHI vault database. pseudonymize_batch() must be called exactly
    twice total — once per column — regardless of row count."""
    call_count = 0
    real_batch = data_uploads_module.pseudonymize_batch

    async def _counting_batch(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return await real_batch(*args, **kwargs)

    monkeypatch.setattr(data_uploads_module, "pseudonymize_batch", _counting_batch)

    rows = "".join(f"Provider {i % 5},{1000 + i},A09\n" for i in range(30))
    csv_bytes = ("name,nin,diagnosis_code\n" + rows).encode()
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Large Roster", user)

    assert call_count == 2  # once for "name", once for "nin" — never once per row
    assert result.row_count == 30

    async with async_session() as session:
        rows_stored = (
            await session.execute(
                select(StructuredDatasetRow)
                .where(StructuredDatasetRow.dataset_id == uuid.UUID(result.dataset_id))
                .order_by(StructuredDatasetRow.row_index)
            )
        ).scalars().all()
    # Dedup held across the whole batch: "Provider 0" appears at row_index 0, 5, 10, ... and must
    # always resolve to the same token.
    assert rows_stored[0].row_data["name"] == rows_stored[5].row_data["name"] == rows_stored[10].row_data["name"]
    assert rows_stored[0].row_data["name"] != rows_stored[1].row_data["name"]


async def test_org_viewer_is_refused(org_id):
    user = UserContext(user_id="viewer-1", tenant_id=org_id, roles=["org_viewer"])
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await upload_tabular_dataset(
                file=_upload_file(b"name\nAmina\n"), display_name="x", user=user, db=db
            )
    assert exc.value.status_code == 403


async def test_oversized_file_is_rejected(org_id):
    from app.core.config import settings

    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    oversized = b"name\n" + b"a\n" * (settings.MAX_TABULAR_UPLOAD_SIZE_MB * 1024 * 1024)

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await upload_tabular_dataset(
                file=_upload_file(oversized), display_name="x", user=user, db=db
            )
    assert exc.value.status_code == 413


async def test_malformed_csv_is_rejected(org_id):
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await upload_tabular_dataset(file=_upload_file(b""), display_name="x", user=user, db=db)
    assert exc.value.status_code == 422


async def test_two_uploads_for_same_tenant_get_independent_datasets(org_id):
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result1 = await _upload_and_wait(b"name\nAmina Bello\n", "Batch 1", user)
    result2 = await _upload_and_wait(b"name\nAmina Bello\n", "Batch 2", user)

    assert result1.dataset_id != result2.dataset_id
    # Same underlying value, same tenant+column -> deterministic pseudonymization gives the SAME
    # token across both datasets' rows for "name", since column_key is dataset-scoped in THIS
    # capability (f"{dataset_id}:{column_name}") -- confirms the tokens are actually DIFFERENT
    # here, documenting that uploaded-dataset tokens are not cross-dataset-joinable by design.
    assert result1.sample_rows[0]["name"] != result2.sample_rows[0]["name"]


async def test_list_datasets_surfaces_uploader_id(org_id):
    user = UserContext(user_id="admin-42", tenant_id=org_id, roles=["org_admin"])
    await _upload_and_wait(b"name\nAmina Bello\n", "Roster", user)
    async with async_session() as db:
        summaries = await list_tabular_datasets(user=user, db=db)

    assert len(summaries) == 1
    # The orchestrator only ever has the uploader's id (no name/email claim reaches it) -- this
    # is the raw UserContext.user_id, not a name, and not empty/omitted.
    assert summaries[0].created_by == "admin-42"


async def test_upload_returns_immediately_with_ingesting_status_and_real_columns(org_id):
    """The core async-upload contract: POST returns before row transform/persist and before any
    LLM suggestion runs — status="ingesting", empty sample_rows/warnings, src=None — but columns
    are already real, since classification is local/fast and happens before this response is built."""
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    before = set(data_uploads_module._background_ingestion_tasks)

    async with async_session() as db:
        result = await upload_tabular_dataset(
            file=_upload_file(b"name,diagnosis_code\nAmina Bello,A09\n"), display_name="Roster", user=user, db=db
        )

    assert result.status == "ingesting"
    assert result.row_count == 1  # already known — parsing happened inline
    by_name = {c.column_name: c for c in result.columns}
    assert by_name["name"].classification == "direct_identifier"  # classification also inline
    assert result.sample_rows == []  # NOT yet transformed/persisted
    assert result.src is None  # NOT yet LLM-suggested
    assert result.warnings.date_issues == {}

    # Let the background task finish before the test's cleanup fixture tears down the tenant —
    # otherwise the task's own DB writes race the fixture's DELETEs.
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)


async def test_get_tabular_dataset_reflects_ready_status_with_full_result(org_id):
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(b"name,department,cost\nAmina Bello,Cardiology,500\n", "Roster", user)

    assert result.status == "ready"
    assert result.error is None
    assert result.report_type is not None  # LLM-suggested, now populated
    assert result.src is not None  # vocabulary, now populated
    assert len(result.sample_rows) == 1
    assert result.sample_rows[0]["name"].startswith("phi_tok_")


async def test_background_ingestion_failure_marks_dataset_failed_not_stuck_ingesting(org_id, monkeypatch):
    """A dataset must never be left silently stuck at status="ingesting" forever — if the background
    task raises for any reason, the dataset must reach a terminal, visible status="failed" with a
    real error message instead."""

    async def _boom(*args, **kwargs):
        raise RuntimeError("simulated background ingestion failure")

    monkeypatch.setattr(data_uploads_module, "suggest_report_type", _boom)

    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        initial = await upload_tabular_dataset(
            file=_upload_file(b"name\nAmina Bello\n"), display_name="Roster", user=user, db=db
        )
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)

    async with async_session() as db:
        result = await get_tabular_dataset(dataset_id=initial.dataset_id, user=user, db=db)

    assert result.status == "failed"
    assert "simulated background ingestion failure" in result.error


async def test_sweep_orphaned_ingestions_marks_stuck_datasets_failed(org_id):
    """Simulates what a real worker-process restart mid-ingestion leaves behind: a dataset stuck at
    status="ingesting" with nothing left running to ever finish it. The startup sweep
    (app/main.py's lifespan) must fail these out explicitly, not leave them stuck forever."""
    from app.api.v2.data_uploads import sweep_orphaned_ingestions

    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    async with async_session() as db:
        tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(org_id)
        orphan = StructuredDataset(
            tenant_id=tenant.tenant_id,
            display_name="Orphaned Upload",
            source_filename="orphan.csv",
            file_hash="deadbeef",
            status="ingesting",
            row_count=1,
            created_by="admin-1",
        )
        db.add(orphan)
        await db.commit()
        orphan_id = orphan.dataset_id

    swept = await sweep_orphaned_ingestions()
    assert swept >= 1

    async with async_session() as db:
        result = await get_tabular_dataset(dataset_id=str(orphan_id), user=user, db=db)
    assert result.status == "failed"
    assert "restart" in result.error.lower()


async def test_get_tabular_dataset_404s_for_unknown_dataset(org_id):
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await get_tabular_dataset(dataset_id=str(uuid.uuid4()), user=user, db=db)
    assert exc.value.status_code == 404


async def test_professional_role_columns_are_non_identifying(org_id):
    """Real bug found live (2026-08-10, analyst field test): Specialty / User Type / Clinician Type
    / Service Area all fell to the fail-closed UNCLASSIFIED/PSEUDONYMIZE default on a real Epic
    Signal upload. That made specialty — a core healthcare performance dimension — impossible to
    group or compare by, and led the query planner to silently answer a "by specialty" question
    grouped by Department instead. These name a professional ROLE shared by many clinicians, not
    one specific person, exactly like `department` already in the same allowlist."""
    csv_bytes = (
        b"Clinician Name,Specialty,User Type,Service Area,value\n"
        b"Dr Amina Bello,Cardiology,Physician,Ambulatory,10\n"
    )
    user = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    result = await _upload_and_wait(csv_bytes, "Roles", user, filename="roles.csv")
    by_name = {c.column_name: c for c in result.columns}

    for role_column in ("Specialty", "User Type", "Service Area"):
        assert by_name[role_column].classification == "non_identifying", role_column
        assert by_name[role_column].transform_strategy == "passthrough", role_column

    assert result.sample_rows[0]["Specialty"] == "Cardiology"
    assert result.sample_rows[0]["User Type"] == "Physician"
    assert result.sample_rows[0]["Service Area"] == "Ambulatory"
    # The boundary this must never cross: the clinician's own NAME stays protected.
    assert by_name["Clinician Name"].classification == "provider_identifier"
    assert str(result.sample_rows[0]["Clinician Name"]).startswith("phi_tok_")
