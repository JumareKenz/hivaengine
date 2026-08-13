"""
Real Postgres exercise of app/core/dataset_queries.py::list_distinct_column_values — uploads a real
dataset via the real upload route, then proves: (1) it returns every distinct value for a column
whose cardinality fits under the limit, (2) it correctly reports truncation via a real
COUNT(DISTINCT ...) comparison — not the `len(values) == limit` approximation that would be wrong
exactly when the true count equals the limit — when cardinality exceeds it.
"""

import asyncio
import io
import uuid

import pytest
from fastapi import UploadFile
from sqlalchemy import delete, select

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.data_uploads import upload_tabular_dataset
from app.core.database import async_session
from app.core.dataset_queries import list_distinct_column_values
from app.core.graph_state import UserContext
from app.core.phi_vault_database import phi_vault_session
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant


def _upload_file(content: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(content), filename="metrics.csv")


async def _upload_and_wait(csv_bytes: bytes, display_name: str, admin: UserContext) -> str:
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        upload_result = await upload_tabular_dataset(
            file=_upload_file(csv_bytes), display_name=display_name, user=admin, db=db
        )
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)
    return upload_result.dataset_id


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


async def test_returns_every_distinct_value_and_reports_not_truncated_when_under_the_limit(org_id):
    csv_bytes = b"metric,value\nAlpha,1\nBeta,2\nGamma,3\nAlpha,4\n"  # 3 distinct, one repeated
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Small Metrics", admin)

    async with async_session() as session:
        values, truncated = await list_distinct_column_values(session, uuid.UUID(dataset_id), "metric", limit=10)

    assert sorted(values) == ["Alpha", "Beta", "Gamma"]
    assert truncated is False


async def test_reports_truncated_precisely_when_true_count_exceeds_the_limit(org_id):
    """Real bug found live (M&E field-test simulation, 2026-08-09): a real Epic Signal upload had
    385 distinct metrics silently cut to 200 with no signal anything was missing. This proves the
    fix's precision specifically: a limit of exactly 5 against 6 real distinct values must report
    `truncated=True` — a naive `len(values) == limit` check would also pass this case, but would
    incorrectly also fire when the true count EXACTLY equals the limit (the next test)."""
    csv_bytes = ("metric,value\n" + "".join(f"Metric{i},1\n" for i in range(6))).encode()
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Six Metrics", admin)

    async with async_session() as session:
        values, truncated = await list_distinct_column_values(session, uuid.UUID(dataset_id), "metric", limit=5)

    assert len(values) == 5
    assert truncated is True


async def test_exact_count_equal_to_the_limit_is_not_falsely_reported_as_truncated(org_id):
    """The precise case a naive len(values) == limit check gets wrong: exactly 5 distinct values
    against a limit of 5 is complete, not truncated — every real value was returned, nothing was
    cut off. Proves list_distinct_column_values uses a real COUNT(DISTINCT ...) comparison, not an
    approximation that would incorrectly flag this as truncated."""
    csv_bytes = ("metric,value\n" + "".join(f"Metric{i},1\n" for i in range(5))).encode()
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Exactly Five Metrics", admin)

    async with async_session() as session:
        values, truncated = await list_distinct_column_values(session, uuid.UUID(dataset_id), "metric", limit=5)

    assert len(values) == 5
    assert truncated is False
