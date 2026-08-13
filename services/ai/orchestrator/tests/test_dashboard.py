"""
Real Postgres exercise of the Hivadox Home Dashboard endpoints (Task 3) — uploads real datasets in
both shapes (Epic Signal-style: department + provider_name; synthetic DHIS2-style: ward, no
provider column) through the real upload route, then calls the dashboard route functions directly,
matching this suite's established convention (see test_data_uploads.py's own docstring).

Verification standard, matching what was asked: (1) the src schema binds correctly for both shapes,
(2) outlier "entity" values are proven to be the already-tokenized phi_tok_... values, never
anything resolved or guessed, end to end through the real HTTP-shaped response, (3) trend spans
multiple datasets deterministically (report_type is set directly, sidestepping LLM
non-determinism — the trend arithmetic itself is what's under test here, not classification).
"""

import io
import uuid

import pytest
from sqlalchemy import delete, select

import asyncio

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.dashboard import get_dashboard_metrics, get_dashboard_summary
from app.api.v2.data_uploads import get_dataset_schema, get_tabular_dataset, upload_tabular_dataset
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.core.phi_vault_database import phi_vault_session
from app.fabric.adapters import PostgresAuditSink
from app.fabric.host import CapabilityHost
from app.fabric.phi_resolve_provider_names import ResolveProviderNamesCapability
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from fastapi import HTTPException, UploadFile
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.contracts import CapabilityContext, CapabilityRequest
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


def _admin(org_id: str) -> UserContext:
    return UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])


async def _upload(org_id: str, csv_bytes: bytes, **kwargs) -> "object":
    """Uploads via the real (now asynchronous — see data_uploads.py's module docstring) route
    function, waits for its background ingestion task to finish, then returns the fully-populated
    result via GET — matching this suite's own established convention of exercising the real
    upload path, just with the wait made explicit instead of implicit in one blocking call."""
    admin = _admin(org_id)
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        initial = await upload_tabular_dataset(
            file=_upload_file(csv_bytes), display_name="Batch", user=admin, db=db, **kwargs
        )
    new_tasks = data_uploads_module._background_ingestion_tasks - before
    await asyncio.gather(*new_tasks)
    async with async_session() as db:
        return await get_tabular_dataset(dataset_id=initial.dataset_id, user=admin, db=db)


# ---------------------------------------------------------------------------
# /summary and /metrics — Epic Signal-shaped, with a real outlier and a real token entity
# ---------------------------------------------------------------------------

_EPIC_CSV = (
    b"department,provider_name,documentation_minutes\n"
    b"Cardiology,Dr. A,50\n"
    b"Cardiology,Dr. B,51\n"
    b"Cardiology,Dr. C,49\n"
    b"Cardiology,Dr. D,52\n"
    b"Cardiology,Dr. E,48\n"
    b"Cardiology,Dr. F,5\n"  # a real low-end outlier within a 6-person peer group
)


async def test_summary_and_metrics_surface_a_real_outlier_as_a_token_not_a_name(org_id):
    result = await _upload(org_id, _EPIC_CSV)
    assert result.src.org_unit_column == "department"

    admin = _admin(org_id)
    async with async_session() as db:
        summary = await get_dashboard_summary(dataset_id=None, user=admin, db=db)

    assert summary.dataset_id == result.dataset_id
    assert summary.src.org_unit_column == "department"
    assert summary.freshness.last_upload_at
    assert summary.freshness.period_start is None or isinstance(summary.freshness.period_start, str)
    assert len(summary.insight_cards) >= 1
    card_text = summary.insight_cards[0].text
    # The card names the metric and the department, real vocabulary — never a raw provider name or
    # a token, matching ADR-011's 2026-08-07 update: nothing here needs resolving.
    assert "Dr. F" not in card_text
    assert "phi_tok_" not in card_text
    assert "Cardiology" in card_text

    async with async_session() as db:
        metrics = await get_dashboard_metrics(
            dataset_id=result.dataset_id, metric="documentation_minutes", group_by=None, user=admin, db=db
        )
    assert metrics.group_by == "department"
    block = metrics.metrics[0]
    assert block.metric == "documentation_minutes"
    assert len(block.peer_comparison) == 1  # one group, "Cardiology"
    assert block.peer_comparison[0].group == "Cardiology"

    low_outliers = [o for o in block.outliers if o.direction == "below"]
    assert len(low_outliers) == 1
    outlier = low_outliers[0]
    assert outlier.value == 5.0
    # This is the core PHI-safety proof for Task 3: the outlier's entity is the row's own
    # provider_name value AS STORED — already tokenized at write time — never a raw "Dr. F".
    assert outlier.entity.startswith("phi_tok_")
    assert outlier.entity != "Dr. F"

    # trend includes at least this dataset's own point.
    assert any(p.dataset_id == result.dataset_id for p in block.trend)


async def test_unknown_metric_query_param_is_rejected(org_id):
    result = await _upload(org_id, _EPIC_CSV)
    admin = _admin(org_id)
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await get_dashboard_metrics(dataset_id=result.dataset_id, metric="not_a_real_metric", group_by=None, user=admin, db=db)
    assert exc.value.status_code == 422


async def test_group_by_override_rejects_an_unsafe_column(org_id):
    result = await _upload(org_id, _EPIC_CSV)
    admin = _admin(org_id)
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await get_dashboard_metrics(dataset_id=result.dataset_id, metric=None, group_by="provider_name", user=admin, db=db)
    assert exc.value.status_code == 422
    assert "provider_identifier" in exc.value.detail


# ---------------------------------------------------------------------------
# Long-format — one row = one (entity, metric) pair, e.g. Epic Signal's real export shape. Two
# metrics on wildly different scales ("Time in Basket" ~50, "Orders Placed" ~500) sharing one
# generic "value" column — if per-metric filtering is broken (rows blended across metrics), the
# real, genuine low-end outlier in "Orders Placed" (50, next to peers ~500) would be invisible:
# blended with "Time in Basket"'s ~50-scale values, 50 looks completely unremarkable.
# ---------------------------------------------------------------------------

_LONG_FORMAT_CSV = (
    b"metric,department,value\n"
    b"Time in Basket,Cardiology,50\n"
    b"Time in Basket,Cardiology,51\n"
    b"Time in Basket,Cardiology,49\n"
    b"Time in Basket,Cardiology,52\n"
    b"Time in Basket,Cardiology,48\n"
    b"Time in Basket,Cardiology,5\n"
    b"Orders Placed,Cardiology,500\n"
    b"Orders Placed,Cardiology,510\n"
    b"Orders Placed,Cardiology,490\n"
    b"Orders Placed,Cardiology,520\n"
    b"Orders Placed,Cardiology,480\n"
    b"Orders Placed,Cardiology,50\n"
)


async def test_long_format_dataset_detected_and_metrics_keyed_by_metric_name(org_id):
    result = await _upload(org_id, _LONG_FORMAT_CSV)
    assert result.src.metric_name_column == "metric"
    assert set(result.src.metrics.keys()) == {"Time in Basket", "Orders Placed"}
    # The real metric name is the value, not a phi_tok_ token — Part 1's fix.
    assert result.sample_rows[0]["metric"] in ("Time in Basket", "Orders Placed")
    assert not result.sample_rows[0]["metric"].startswith("phi_tok_")
    assert result.src.metrics_truncated is False  # well under any real ceiling


async def test_long_format_dataset_discloses_metrics_truncated_when_it_genuinely_is(org_id, monkeypatch):
    """Real bug found live (M&E field-test simulation, 2026-08-09): a real Epic Signal upload had
    385 distinct metrics silently cut to 200 with nothing in the API response indicating anything
    was missing. Lowers the real safety ceiling to 2 (monkeypatched, not a separate small-dataset
    trick) so a dataset with 3 real distinct metrics genuinely exceeds it, proving the disclosure
    reaches the actual HTTP-shaped upload response, not just the underlying query helper."""
    import app.api.v2.data_uploads as data_uploads_module

    async def _limited_list_distinct_column_values(session, dataset_id, column_name, limit=2):
        from app.core.dataset_queries import list_distinct_column_values as real

        return await real(session, dataset_id, column_name, limit=2)

    monkeypatch.setattr(data_uploads_module, "list_distinct_column_values", _limited_list_distinct_column_values)

    csv_bytes = b"metric,value\nAlpha,1\nBeta,2\nGamma,3\n"  # 3 distinct metrics, limit patched to 2
    result = await _upload(org_id, csv_bytes)

    assert result.src.metric_name_column == "metric"
    assert len(result.src.metrics) == 2
    assert result.src.metrics_truncated is True


async def test_long_format_outliers_are_computed_per_metric_not_blended(org_id):
    await _upload(org_id, _LONG_FORMAT_CSV)
    admin = _admin(org_id)

    async with async_session() as db:
        time_in_basket = await get_dashboard_metrics(
            dataset_id=None, metric="Time in Basket", group_by=None, user=admin, db=db
        )
    tib_block = time_in_basket.metrics[0]
    tib_low = [o for o in tib_block.outliers if o.direction == "below"]
    assert len(tib_low) == 1
    assert tib_low[0].value == 5.0
    assert tib_low[0].peer_median == 49.5  # only this metric's 6 rows, never Orders Placed's ~500s

    async with async_session() as db:
        orders_placed = await get_dashboard_metrics(
            dataset_id=None, metric="Orders Placed", group_by=None, user=admin, db=db
        )
    op_block = orders_placed.metrics[0]
    op_low = [o for o in op_block.outliers if o.direction == "below"]
    # The real proof this isn't blended: 50 sits right at the OTHER metric's median (50.5) and
    # would look completely unremarkable there — it's only a genuine outlier relative to ITS OWN
    # peer group's ~500 median. If rows were blended across metrics (the pre-fix behavior), this
    # value would never be flagged at all.
    assert len(op_low) == 1
    assert op_low[0].value == 50.0
    assert op_low[0].peer_median == 495.0


# ---------------------------------------------------------------------------
# DHIS2-shaped — no provider column, entity falls back to the group value
# ---------------------------------------------------------------------------

_DHIS2_CSV = (
    b"ward,penta3_coverage_pct\n"
    b"Maternity Ward,91\n"
    b"Maternity Ward,92\n"
    b"Maternity Ward,90\n"
    b"Maternity Ward,93\n"
    b"Maternity Ward,89\n"
    b"Maternity Ward,10\n"
)


async def test_dhis2_shaped_dataset_falls_back_to_group_as_entity(org_id):
    result = await _upload(org_id, _DHIS2_CSV)
    assert result.src.org_unit_column == "ward"

    admin = _admin(org_id)
    async with async_session() as db:
        metrics = await get_dashboard_metrics(
            dataset_id=result.dataset_id, metric="penta3_coverage_pct", group_by=None, user=admin, db=db
        )
    block = metrics.metrics[0]
    low = [o for o in block.outliers if o.direction == "below"]
    assert len(low) == 1
    assert low[0].entity == "Maternity Ward"  # no provider_identifier column exists in this shape


# ---------------------------------------------------------------------------
# Trend across two datasets — report_type set directly to sidestep LLM non-determinism
# ---------------------------------------------------------------------------

async def test_trend_spans_two_datasets_of_the_same_report_type(org_id):
    result_a = await _upload(org_id, b"department,documentation_minutes\nCardiology,40\n")
    result_b = await _upload(org_id, b"department,documentation_minutes\nCardiology,60\n")

    async with async_session() as session:
        for dataset_id in (result_a.dataset_id, result_b.dataset_id):
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            dataset.report_type = "finance"  # same known value on both, deterministically
        await session.commit()

    admin = _admin(org_id)
    async with async_session() as db:
        metrics = await get_dashboard_metrics(
            dataset_id=result_b.dataset_id, metric="documentation_minutes", group_by=None, user=admin, db=db
        )
    block = metrics.metrics[0]
    values = sorted(p.value for p in block.trend)
    assert values == [40.0, 60.0]


# ---------------------------------------------------------------------------
# GET .../schema returns exactly what the upload response persisted
# ---------------------------------------------------------------------------

async def test_get_dataset_schema_matches_upload_response(org_id):
    result = await _upload(org_id, _EPIC_CSV)
    admin = _admin(org_id)
    async with async_session() as db:
        schema = await get_dataset_schema(dataset_id=result.dataset_id, user=admin, db=db)
    assert schema.src == result.src


# ---------------------------------------------------------------------------
# provider_identifier_column — real end-to-end proof, not just field presence
# ---------------------------------------------------------------------------

def _build_capability_host(session) -> CapabilityHost:
    registry = CapabilityRegistry()
    registry.register(ResolveProviderNamesCapability())
    return CapabilityHost(registry=registry, audit_sink=PostgresAuditSink(session), events=NullEventPublisher())


async def test_provider_identifier_column_actually_resolves_end_to_end(org_id):
    """The real verification standard: the field isn't just present, its VALUE is the
    column_name that makes a real data.resolve_provider_names call succeed — not a 422 — using
    an actual outlier's own token, exactly as the frontend would call it."""
    result = await _upload(org_id, _EPIC_CSV)
    admin = _admin(org_id)

    async with async_session() as db:
        metrics = await get_dashboard_metrics(
            dataset_id=result.dataset_id, metric="documentation_minutes", group_by=None, user=admin, db=db
        )
    block = metrics.metrics[0]
    assert block.provider_identifier_column == "provider_name"

    outlier = next(o for o in block.outliers if o.direction == "below")
    assert outlier.entity.startswith("phi_tok_")

    async with async_session() as session:
        host = _build_capability_host(session)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_viewer"])
        capability_result = await host.invoke(
            "data.resolve_provider_names",
            CapabilityRequest(
                payload={
                    "dataset_id": result.dataset_id,
                    "column_name": block.provider_identifier_column,
                    "tokens": [outlier.entity],
                }
            ),
            ctx,
        )

    # Success, not the 422 hard-refusal a wrong column_name guess would trigger — this is what
    # was actually broken before: the frontend had no way to avoid guessing.
    assert capability_result.success is True
    assert capability_result.output["ticket"]
    assert capability_result.output["resolve_url"].endswith("/resolve")
    assert capability_result.output["expires_in_seconds"] > 0


async def test_provider_identifier_column_is_null_when_dataset_has_no_such_column(org_id):
    result = await _upload(org_id, _DHIS2_CSV)
    admin = _admin(org_id)
    async with async_session() as db:
        metrics = await get_dashboard_metrics(
            dataset_id=result.dataset_id, metric="penta3_coverage_pct", group_by=None, user=admin, db=db
        )
    assert metrics.metrics[0].provider_identifier_column is None
