"""
Real Postgres exercise of TabularConnector / data.query_uploads (Phase B) — uploads a real dataset
through the actual upload route, then queries it through the actual capability-API path
(ConnectorCapability wrapping TabularConnector wrapping PhiRedactingConnector), proving the whole
upload -> query loop works end to end, not just its parts in isolation.
"""

import asyncio
import io
import json
import re
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.data_uploads import upload_tabular_dataset
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.core.phi_vault_database import phi_vault_session
from app.fabric.connector_capability import ConnectorCapability
from app.fabric.registry import build_default_connector_registry
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from app.repositories.tenant_repo import TenantRepository
from fastapi import UploadFile
from shared.fabric.contracts import CapabilityContext, CapabilityRequest


def _upload_file(content: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(content), filename="claims.csv")


async def _upload_and_wait(csv_bytes: bytes, display_name: str, admin: UserContext) -> str:
    # Upload is asynchronous (data_uploads.py's module docstring) — data.query_uploads requires
    # status="ready" (see TabularConnector.query), so this waits for the background ingestion
    # task to finish before returning the dataset_id, rather than just the initial response.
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


async def test_upload_then_query_via_capability_api(org_id):
    csv_bytes = (
        b"name,diagnosis_code,admission_cost\n"
        b"Amina Bello,A09,15000\n"
        b"Yusuf Ibrahim,J18,22000\n"
    )
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Claims Batch", admin)

    # Now query it through the REAL capability-API path — same ConnectorCapability/
    # PhiRedactingConnector/TabularConnector chain a live POST /capabilities/data.query_uploads/
    # invoke would run.
    connectors = build_default_connector_registry()
    tabular_connector = connectors.get("tabular")
    capability = ConnectorCapability(
        tabular_connector, name="data.query_uploads", title="Query uploads", description="test",
    )

    ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)

    result = await capability.execute(CapabilityRequest(payload={"question": "How many rows are there?"}), ctx)

    assert result.success is True
    assert result.output["row_count"] == 2
    # De-identification held even through the query path: names never appear raw in the answer.
    assert "Amina Bello" not in (result.output["answer"] or "")
    assert "Yusuf Ibrahim" not in (result.output["answer"] or "")
    for row in result.output["data"]:
        assert row["name"] != "Amina Bello"
        assert row["name"] != "Yusuf Ibrahim"
        assert row["diagnosis_code"] in ("A09", "J18")


async def test_documentation_minutes_returns_real_number_not_a_phi_token(org_id):
    """End-to-end regression for the bug PhiRedactingConnector's dataset-backed policy sourcing
    fixed: `documentation_minutes` is a plain numeric column with no identifying hint match — stored
    PASSTHROUGH at upload time (see data_uploads.py's numeric-column override) — and must still come
    back as its real value through the exact chain `data.query_uploads` runs in production
    (ConnectorCapability -> TabularConnector -> PhiRedactingConnector), not a phi_tok_ token from a
    read-time re-check that used to always see an empty confirmed policy for a dataset."""
    csv_bytes = (
        b"provider_name,department,documentation_minutes\n"
        b"Dr. Amina Bello,Cardiology,42\n"
        b"Dr. Yusuf Ibrahim,Cardiology,38\n"
    )
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Cardiology Roster", admin)

    connectors = build_default_connector_registry()
    tabular_connector = connectors.get("tabular")
    capability = ConnectorCapability(
        tabular_connector, name="data.query_uploads", title="Query uploads", description="test",
    )
    ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)

    result = await capability.execute(
        CapabilityRequest(payload={"question": "What is the average documentation time in Cardiology?"}), ctx
    )

    assert result.success is True
    for row in result.output["data"]:
        assert row["documentation_minutes"] in ("42", "38")
        assert not str(row["documentation_minutes"]).startswith("phi_tok_")
        # provider_name is a real direct identifier and must still be protected — the fix must not
        # have weakened defense-in-depth for columns that actually need it.
        assert row["provider_name"] not in ("Dr. Amina Bello", "Dr. Yusuf Ibrahim")
        assert str(row["provider_name"]).startswith("phi_tok_")
    # The narration is LLM-composed and may summarize (e.g. "40") rather than quote the raw
    # per-row values, so only the token-leak property is asserted here — the exact numeric
    # pass-through is already proven deterministically via result.output["data"] above.
    assert "phi_tok_" not in (result.output["answer"] or "")


async def test_truncated_query_answer_carries_a_deterministic_sample_caveat(org_id):
    """Real bug found live (M&E field-test simulation, 2026-08-09): the LLM narrating a query
    answer was TOLD the result was a truncated sample, but honoring that in its own prose was
    inconsistent — a real session got "1 distinct department" stated as plain fact against a true
    count of 243. Fixed by making the caveat deterministic (prepended in code, not left to the
    LLM) whenever data.query_uploads only sees a sample — proven here with 205 rows (5 over
    MAX_ROWS_FOR_LLM_ANSWER=200) so the truncation path is genuinely exercised, not a hypothetical."""
    from app.tools.connectors.tabular import MAX_ROWS_FOR_LLM_ANSWER

    row_count = MAX_ROWS_FOR_LLM_ANSWER + 5
    rows = "".join(f"Department {i},A09\n" for i in range(row_count))
    csv_bytes = ("department,diagnosis_code\n" + rows).encode()
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Large Roster", admin)

    connectors = build_default_connector_registry()
    tabular_connector = connectors.get("tabular")
    capability = ConnectorCapability(
        tabular_connector, name="data.query_uploads", title="Query uploads", description="test",
    )
    ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)

    # A genuinely NON-aggregation question, so the sample+narrate fallback is really exercised.
    # (An earlier version of this test asked "how many distinct departments are there?" — once the
    # aggregation engine learned count_distinct that question started returning a real exact count
    # over every row instead, which is strictly better but no longer tests this path at all.)
    result = await capability.execute(
        CapabilityRequest(payload={"question": "Describe what kind of information these rows contain."}), ctx
    )

    assert result.success is True
    answer = result.output["answer"] or ""
    assert answer.startswith("**Note: based on a")
    assert str(row_count) in answer  # the TRUE total row count, not the sample size, is disclosed
    assert result.output["row_count"] == row_count  # the real total — unaffected by the LLM-facing cap

    # The disclosed sample size must be what the model ACTUALLY saw, not the row cap. The prompt
    # payload is bounded by a character budget too (whole rows only, see fit_rows_to_budget), and
    # the old caveat announced 200 rows regardless — overstating the evidence behind the answer,
    # which is a second error rather than a caveat. Parsed from the sentence itself so the two can
    # never drift apart again.
    import re as _re
    disclosed = int(_re.search(r"based on a (\d+)-row sample", answer).group(1))
    assert 0 < disclosed <= MAX_ROWS_FOR_LLM_ANSWER
    assert f"the answer below sees {disclosed} of them" in answer

    # Real bug found live (2026-08-09): `data` used to be the ENTIRE dataset regardless of size —
    # for a real 151,244-row dataset this measured as a single 92.6 MB artifact_update SSE event,
    # almost certainly what looked like a hung/blank chat response in a real browser. `data` must
    # match exactly the (bounded) rows the narration was actually computed from, never the full set.
    assert len(result.output["data"]) == MAX_ROWS_FOR_LLM_ANSWER
    assert len(result.output["data"]) < result.output["row_count"]


async def test_count_distinct_over_a_dataset_larger_than_the_sample_cap_is_exact(org_id, monkeypatch):
    """The counterpart to the test above, and the reason its question had to change: a count-style
    question over a dataset far larger than the sample cap must be answered by real SQL over EVERY
    row. Live-verified as the exact failure this replaced — a real session reported "1 distinct
    department" from a 200-row sample against a true count of 243.

    The classifier is stubbed, matching this file's own convention for LLM-judgment steps, because
    that call is genuinely nondeterministic even at temperature=0.0 (measured 2026-08-10: the same
    count question routed to real SQL on 2 runs and fell back to the sample on a 3rd; a bounded
    retry — see TestQuantitativeRetry — narrows but cannot close that gap). Asserting real routing
    here would make the SUITE ~90% reliable, which is its own defect; what this test must actually
    guarantee is that once a count_distinct plan is chosen, the number is exact over all 205 rows
    and never sampled."""
    from app.core.tabular_query_engine import AggregationPlan
    from app.tools.connectors.tabular import MAX_ROWS_FOR_LLM_ANSWER

    row_count = MAX_ROWS_FOR_LLM_ANSWER + 5
    rows = "".join(f"Department {i},A09\n" for i in range(row_count))
    csv_bytes = ("department,diagnosis_code\n" + rows).encode()
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Large Roster", admin)

    connectors = build_default_connector_registry()
    wrapped = connectors.get("tabular")
    capability = ConnectorCapability(
        wrapped, name="data.query_uploads", title="Query uploads", description="test",
    )
    monkeypatch.setattr(
        wrapped._inner, "_classify_aggregation",
        AsyncMock(return_value=AggregationPlan(
            can_answer=True, kind="aggregate", aggregate="count_distinct", metric="department",
        )),
    )
    ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)

    result = await capability.execute(
        CapabilityRequest(payload={"question": "How many distinct departments are there?"}), ctx
    )

    assert result.success is True
    answer = result.output["answer"] or ""
    assert str(row_count) in answer  # every department is distinct in this fixture -> 205
    assert "sample" not in answer.lower()


async def test_untruncated_query_answer_carries_no_sample_caveat(org_id):
    """The caveat must be conditional, not unconditional noise on every answer — a dataset small
    enough that data.query_uploads sees every row must not get a misleading "based on a sample"
    warning."""
    csv_bytes = b"department,diagnosis_code\nCardiology,A09\nOncology,J18\n"
    admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
    dataset_id = await _upload_and_wait(csv_bytes, "Small Roster", admin)

    connectors = build_default_connector_registry()
    tabular_connector = connectors.get("tabular")
    capability = ConnectorCapability(
        tabular_connector, name="data.query_uploads", title="Query uploads", description="test",
    )
    ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)

    result = await capability.execute(
        CapabilityRequest(payload={"question": "Describe what kind of information these rows contain."}), ctx
    )

    assert result.success is True
    answer = result.output["answer"] or ""
    assert "based on a" not in answer
    assert "row sample" not in answer
    # Regression guard for the data-bounding fix: an untruncated query's `data` must still equal
    # every real row (2), not a smaller or different set — bounding to MAX_ROWS_FOR_LLM_ANSWER
    # must be a strict no-op when the dataset is already under that cap.
    assert len(result.output["data"]) == 2 == result.output["row_count"]


async def test_unknown_dataset_id_reports_not_found(org_id):
    # A real tenant bridge row must exist first — otherwise ConnectorCapability's own tenant
    # resolution rejects the call before ever reaching TabularConnector, which would test the
    # wrong thing (unknown tenant, not unknown dataset).
    async with async_session() as session:
        await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        await session.commit()

    connectors = build_default_connector_registry()
    tabular_connector = connectors.get("tabular")
    capability = ConnectorCapability(
        tabular_connector, name="data.query_uploads", title="Query uploads", description="test",
    )
    ctx = CapabilityContext(
        tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=str(uuid.uuid4())
    )

    result = await capability.execute(CapabilityRequest(payload={"question": "anything"}), ctx)
    assert result.success is False


class TestValidatePlan:
    """Pure unit tests of app/core/tabular_query_engine.py::validate_plan — real bug found live
    (2026-08-09): a plan's fields must never be trusted directly, since an LLM regularly proposes
    a column/metric name that looks plausible but isn't real (or isn't safe). These construct
    StructuredDataset/StructuredDatasetColumn objects in-memory (no DB needed — validate_plan only
    reads already-loaded attributes, never queries)."""

    def _dataset(self, **overrides):
        from app.models.structured_dataset import StructuredDataset

        defaults = dict(
            dataset_id=uuid.uuid4(), tenant_id=uuid.uuid4(), display_name="T", source_filename="t.csv",
            file_hash="x", created_by="u", metric_name_column=None, metric_value_column=None,
        )
        defaults.update(overrides)
        return StructuredDataset(**defaults)

    def _column(self, name, inferred_type, classification, transform_strategy):
        return StructuredDatasetColumn(
            dataset_id=uuid.uuid4(), column_name=name, inferred_type=inferred_type,
            classification=classification, transform_strategy=transform_strategy,
        )

    def test_rejects_plan_when_can_answer_is_false(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        plan = AggregationPlan(can_answer=False, aggregate="count")
        assert validate_plan(plan, dataset, []) is None

    def test_count_needs_no_metric_or_columns_at_all(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        plan = AggregationPlan(can_answer=True, aggregate="count")
        result = validate_plan(plan, dataset, [])
        assert result is not None
        assert result.value_column is None

    def test_rejects_avg_on_a_column_that_doesnt_exist(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        columns = [self._column("revenue", "float", "non_identifying", "passthrough")]
        plan = AggregationPlan(can_answer=True, aggregate="avg", metric="made_up_column")
        assert validate_plan(plan, dataset, columns) is None

    def test_rejects_avg_on_a_direct_identifier_column_even_if_numeric(self):
        """PHI safety: a numeric-typed column classified as identifying (e.g. a patient ID stored
        as a number) must never be aggregated — type alone is not sufficient, classification is
        checked too."""
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        columns = [self._column("patient_id_number", "integer", "direct_identifier", "pseudonymize")]
        plan = AggregationPlan(can_answer=True, aggregate="avg", metric="patient_id_number")
        assert validate_plan(plan, dataset, columns) is None

    def test_rejects_avg_on_a_string_typed_column(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        columns = [self._column("department", "string", "non_identifying", "passthrough")]
        plan = AggregationPlan(can_answer=True, aggregate="avg", metric="department")
        assert validate_plan(plan, dataset, columns) is None

    def test_accepts_avg_on_a_real_safe_numeric_column(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        columns = [self._column("revenue", "float", "non_identifying", "passthrough")]
        plan = AggregationPlan(can_answer=True, aggregate="avg", metric="revenue")
        result = validate_plan(plan, dataset, columns)
        assert result is not None
        assert result.value_column == "revenue"

    def test_rejects_group_by_a_direct_identifier_column(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        columns = [
            self._column("patient_name", "string", "direct_identifier", "pseudonymize"),
        ]
        plan = AggregationPlan(can_answer=True, aggregate="count", group_by="patient_name")
        assert validate_plan(plan, dataset, columns) is None

    def test_accepts_group_by_a_provider_identifier_column(self):
        """Already an irreversible token by the time it's stored — safe to group by, matching
        `_entity_column`'s own precedent elsewhere in this codebase."""
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        columns = [self._column("clinician_name", "string", "provider_identifier", "pseudonymize")]
        plan = AggregationPlan(can_answer=True, aggregate="count", group_by="clinician_name")
        result = validate_plan(plan, dataset, columns)
        assert result is not None
        assert result.group_by == "clinician_name"

    def test_rejects_a_hallucinated_metric_name_for_long_format(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset(metric_name_column="Metric", metric_value_column="Value")
        columns = [
            self._column("Metric", "string", "non_identifying", "passthrough"),
            self._column("Value", "float", "non_identifying", "passthrough"),
        ]
        plan = AggregationPlan(can_answer=True, aggregate="avg", metric="Not A Real Metric")
        result = validate_plan(plan, dataset, columns, known_metric_names=["Time in Basket"])
        assert result is None

    def test_long_format_metric_resolves_to_the_real_value_column_plus_implicit_filter(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset(metric_name_column="Metric", metric_value_column="Value")
        columns = [
            self._column("Metric", "string", "non_identifying", "passthrough"),
            self._column("Value", "float", "non_identifying", "passthrough"),
        ]
        plan = AggregationPlan(can_answer=True, aggregate="avg", metric="Time in Basket")
        result = validate_plan(plan, dataset, columns, known_metric_names=["Time in Basket"])
        assert result is not None
        assert result.value_column == "Value"
        assert any(f.column == "Metric" and f.value == "Time in Basket" for f in result.filters)

    def test_explicit_null_top_level_fields_do_not_raise_a_validation_error(self):
        """Same class of bug the ranking stopgap this module replaces already hit once: Pydantic
        only applies a field default when a key is entirely ABSENT, not when the LLM explicitly
        emits `null`. Every AggregationPlan field is Optional specifically to prevent a repeat."""
        from app.core.tabular_query_engine import AggregationPlan

        plan = AggregationPlan.model_validate({
            "can_answer": None, "aggregate": None, "metric": None, "group_by": None,
            "filters": None, "order_direction": None, "limit": None,
        })
        assert not plan.can_answer

    def test_limit_is_clamped_to_the_real_ceiling(self):
        from app.core.tabular_query_engine import AggregationPlan, MAX_GROUP_ROWS, validate_plan

        dataset = self._dataset()
        columns = [self._column("department", "string", "non_identifying", "passthrough")]
        plan = AggregationPlan(can_answer=True, aggregate="count", group_by="department", limit=99999)
        result = validate_plan(plan, dataset, columns)
        assert result.limit == MAX_GROUP_ROWS

    def test_missing_limit_defaults_sanely_when_grouped(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        dataset = self._dataset()
        columns = [self._column("department", "string", "non_identifying", "passthrough")]
        plan = AggregationPlan(can_answer=True, aggregate="count", group_by="department", limit=None)
        result = validate_plan(plan, dataset, columns)
        assert result.limit == 10


class TestAggregationEndToEnd:
    """Real Postgres exercise through the actual capability-API path — proves the whole
    classify -> validate -> build_statement -> execute -> format_result chain produces real,
    exact numbers computed over EVERY matching row, not a bounded sample. `_classify_aggregation`
    is stubbed (matches this codebase's established convention for LLM-judgment steps — see
    test_insight_capabilities.py's own docstring) since these tests exercise the deterministic
    machinery around that call, not the LLM's own judgment (verified live against production
    instead, the same way every other LLM-driven fix this session was)."""

    async def _upload(self, org_id, csv_bytes, display_name="Aggregation Test"):
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        return await _upload_and_wait(csv_bytes, display_name, admin)

    def _capability(self):
        connectors = build_default_connector_registry()
        wrapped = connectors.get("tabular")
        tabular_connector = wrapped._inner
        return tabular_connector, ConnectorCapability(
            wrapped, name="data.query_uploads", title="Query uploads", description="test",
        )

    async def test_group_by_average_returns_real_exact_means(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = (
            b"department,revenue\n"
            b"Cardiology,100\nCardiology,100\nCardiology,100\n"
            b"Oncology,200\nOncology,200\nOncology,200\n"
            b"Neurology,50\nNeurology,50\nNeurology,50\n"
        )
        dataset_id = await self._upload(org_id, csv_bytes)
        tabular_connector, capability = self._capability()

        monkeypatch.setattr(
            tabular_connector, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(
                can_answer=True, aggregate="avg", metric="revenue", group_by="department",
                order_direction="desc", limit=5,
            )),
        )

        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "which department is the best performing?"}), ctx
        )

        assert result.success is True
        answer = result.output["answer"]
        assert "Oncology" in answer and "200" in answer
        assert answer.index("Oncology") < answer.index("Cardiology") < answer.index("Neurology")
        assert "over every matching row" in answer

    async def test_count_grouped_answers_the_case_that_broke_the_old_ranking_stopgap(self, org_id, monkeypatch):
        """The exact real-world case that motivated replacing the ranking stopgap: "which
        department has the most records" is a COUNT, not an AVERAGE — the old mechanism (which
        only supported ranking by a metric's average or outlier detection) had no way to answer
        this at all and silently fell through to the sample. The general engine answers it
        directly, correctly, over the complete row set."""
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = (
            b"department,x\n"
            + b"Cardiology,1\n" * 5
            + b"Oncology,1\n" * 12
            + b"Neurology,1\n" * 3
        )
        dataset_id = await self._upload(org_id, csv_bytes)
        tabular_connector, capability = self._capability()

        monkeypatch.setattr(
            tabular_connector, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(
                can_answer=True, aggregate="count", group_by="department", order_direction="desc", limit=5,
            )),
        )

        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "which department has the most records?"}), ctx
        )

        assert result.success is True
        answer = result.output["answer"]
        assert "`Oncology` — 12" in answer
        assert answer.index("Oncology") < answer.index("Cardiology") < answer.index("Neurology")

    async def test_long_format_metric_average_over_the_complete_dataset(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = (
            b"department,metric,value\n"
            b"Cardiology,Appointments per Day,10\nCardiology,Appointments per Day,20\n"
            b"Oncology,Appointments per Day,40\nOncology,Appointments per Day,60\n"
        )
        dataset_id = await self._upload(org_id, csv_bytes)
        tabular_connector, capability = self._capability()

        monkeypatch.setattr(
            tabular_connector, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(
                can_answer=True, aggregate="avg", metric="Appointments per Day",
                group_by="department", order_direction="desc", limit=5,
            )),
        )

        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "average appointments per day by department?"}), ctx
        )

        assert result.success is True
        answer = result.output["answer"]
        assert "`Oncology` — 50" in answer  # (40+60)/2
        assert "`Cardiology` — 15" in answer  # (10+20)/2

    async def test_entity_names_stay_protected_in_aggregation_results(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = (
            b"Provider Name,revenue\n"
            b"Dr Amina Bello,100\nDr Amina Bello,100\n"
            b"Dr Yusuf Ibrahim,50\nDr Yusuf Ibrahim,50\n"
        )
        dataset_id = await self._upload(org_id, csv_bytes)
        tabular_connector, capability = self._capability()

        monkeypatch.setattr(
            tabular_connector, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(
                can_answer=True, aggregate="avg", metric="revenue", group_by="Provider Name",
                order_direction="desc", limit=5,
            )),
        )

        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "who generates the most revenue?"}), ctx
        )

        assert result.success is True
        answer = result.output["answer"]
        assert "Dr Amina Bello" not in answer
        assert "Dr Yusuf Ibrahim" not in answer
        assert "phi_tok_" in answer

    async def test_falls_through_to_sample_narrate_when_classifier_says_no(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = b"department,revenue\nCardiology,100\nOncology,200\n"
        dataset_id = await self._upload(org_id, csv_bytes)
        tabular_connector, capability = self._capability()

        monkeypatch.setattr(
            tabular_connector, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(can_answer=False)),
        )

        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "what does this dataset contain?"}), ctx
        )

        assert result.success is True
        assert "over every matching row" not in result.output["answer"]

    async def test_zero_matching_rows_is_a_clean_answer_not_a_crash(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = b"department,revenue\nCardiology,100\n"
        dataset_id = await self._upload(org_id, csv_bytes)
        tabular_connector, capability = self._capability()

        monkeypatch.setattr(
            tabular_connector, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(
                can_answer=True, aggregate="avg", metric="revenue", group_by="department",
                filters=[{"column": "department", "op": "eq", "value": "Nonexistent"}],
            )),
        )

        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "average revenue for the Nonexistent department?"}), ctx
        )

        assert result.success is True
        assert "no matching rows found" in result.output["answer"]


class _FakeGenerateRouter:
    """A minimal stand-in for get_model_router() exposing only .generate(), matching
    TabularConnector._classify_aggregation's own usage (same single-prompt method _answer() and
    the ranking stopgap it replaces already used)."""

    def __init__(self, raw_response: str) -> None:
        self._raw_response = raw_response

    async def generate(self, prompt, *, task, temperature=0.0, **kwargs):
        return self._raw_response


class TestAggregationClassificationParsing:
    """Real bug found live (2026-08-09), generalized here: an LLM explicitly emitting `null` for
    a field that has a Pydantic default must not silently discard the whole plan. Exercises
    _classify_aggregation's real JSON parsing directly, not a pre-built Python object."""

    async def test_explicit_nulls_do_not_discard_a_real_aggregation_decision(self, monkeypatch):
        from app.tools.connectors.tabular import TabularConnector

        raw = json.dumps({
            "can_answer": True, "aggregate": "avg", "metric": "revenue", "group_by": "department",
            "filters": None, "order_direction": "desc", "limit": None,
        })
        monkeypatch.setattr(
            "app.providers.model_router.get_model_router", lambda: _FakeGenerateRouter(raw)
        )

        connector = TabularConnector()
        dataset = StructuredDataset(
            dataset_id=uuid.uuid4(), tenant_id=uuid.uuid4(), display_name="T", source_filename="t.csv",
            file_hash="x", created_by="u",
        )
        columns = [
            StructuredDatasetColumn(
                dataset_id=dataset.dataset_id, column_name="revenue", inferred_type="float",
                classification="non_identifying", transform_strategy="passthrough",
            )
        ]
        plan = await connector._classify_aggregation(
            "which department is the best performing?", dataset=dataset, columns=columns, known_metric_names=None,
        )

        assert plan.can_answer is True
        assert plan.aggregate == "avg"
        assert plan.group_by == "department"
        assert plan.limit is None  # validate_plan's own defaulting handles this, not parsing

    async def test_malformed_json_degrades_safely(self, monkeypatch):
        from app.tools.connectors.tabular import TabularConnector

        monkeypatch.setattr(
            "app.providers.model_router.get_model_router", lambda: _FakeGenerateRouter("not json")
        )

        connector = TabularConnector()
        dataset = StructuredDataset(
            dataset_id=uuid.uuid4(), tenant_id=uuid.uuid4(), display_name="T", source_filename="t.csv",
            file_hash="x", created_by="u",
        )
        plan = await connector._classify_aggregation(
            "who is the best doctor?", dataset=dataset, columns=[], known_metric_names=None,
        )
        assert not plan.can_answer


class TestSelectRelevantMetrics:
    """Real bug found live (2026-08-10, analyst field test): the classifier's metric list was a
    blind `[:150]` alphabetical head of a 385-metric dataset, so 61% of metrics were invisible and
    could never be aggregated — verified by position ("Pajama Time", 136th, routed correctly;
    "Time in In Basket per Day", 230th, silently fell back to the 200-row sample)."""

    def test_returns_everything_unchanged_when_under_the_limit(self):
        from app.core.tabular_query_engine import select_relevant_metrics

        names = ["Alpha", "Beta", "Gamma"]
        assert select_relevant_metrics(names, "anything", limit=10) == names

    def test_asked_for_metric_survives_even_when_alphabetically_last(self):
        from app.core.tabular_query_engine import select_relevant_metrics

        names = [f"Aaa Metric {i:03d}" for i in range(400)] + ["Zzz Pajama Time"]
        selected = select_relevant_metrics(names, "Which clinicians have the highest Pajama Time?", limit=50)
        assert "Zzz Pajama Time" in selected
        assert len(selected) == 50

    def test_exact_phrase_match_outranks_incidental_word_overlap(self):
        from app.core.tabular_query_engine import select_relevant_metrics

        names = ["Time in Notes per Day", "Pajama Time", "Time in Orders per Day"] + [
            f"Filler {i}" for i in range(400)
        ]
        selected = select_relevant_metrics(names, "show me Pajama Time please", limit=5)
        assert selected[0] == "Pajama Time"

    def test_limit_is_respected_exactly(self):
        from app.core.tabular_query_engine import select_relevant_metrics

        names = [f"Metric {i:04d}" for i in range(1000)]
        assert len(select_relevant_metrics(names, "anything at all", limit=42)) == 42


class TestCohortComparison:
    """The analyst's central question — "what are the high performers doing DIFFERENTLY?" — which
    no single aggregate can express. Real Postgres, real uploaded dataset, real SQL."""

    async def _upload(self, org_id, csv_bytes):
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        return await _upload_and_wait(csv_bytes, "Cohort Test", admin)

    def _long_format_csv(self):
        """8 clinicians. burnout is the cohort-defining metric; quickactions is deliberately
        anti-correlated with it (low burnout -> high quickactions) and noise is deliberately
        unrelated, so a correct contrast MUST surface quickactions and not noise."""
        rows = ["clinician,department,metric,value"]
        for i in range(8):
            burnout = 10 * (i + 1)              # 10..80
            quickactions = 100 - 10 * i          # 100..30  (inverse of burnout)
            rows.append(f"Dr {i},Cardiology,burnout,{burnout}")
            rows.append(f"Dr {i},Cardiology,quickactions,{quickactions}")
            rows.append(f"Dr {i},Cardiology,noise,50")
        return ("\n".join(rows) + "\n").encode()

    async def test_cohort_contrast_surfaces_the_real_differentiator(self, org_id):
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import (
            ValidatedCohortComparison, build_cohort_statement, format_cohort_result,
        )

        dataset_id = await self._upload(org_id, self._long_format_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            assert dataset.metric_name_column and dataset.metric_value_column, "fixture must be long-format"
            q = ValidatedCohortComparison(
                cohort_metric="burnout", entity_column="clinician",
                metric_name_column=dataset.metric_name_column,
                metric_value_column=dataset.metric_value_column,
                direction="lowest", cohort_size=4,
            )
            rows = (await session.execute(build_cohort_statement(q, uuid.UUID(dataset_id)))).all()

        answer = format_cohort_result(q, rows)
        # The 4 LOWEST-burnout clinicians (Dr 0..3) average quickactions (100+90+80+70)/4 = 85;
        # the rest (Dr 4..7) average (60+50+40+30)/4 = 45. A real contrast must find this.
        assert "quickactions" in answer
        assert "85" in answer and "45" in answer
        # `noise` is identical (50) on both sides — a 0% difference must never be reported as one.
        assert "noise" not in answer
        # The defining metric itself is tautologically different and must be excluded.
        assert "burnout" not in answer.replace("lowest **burnout**", "").replace("burnout**", "")

    async def test_low_coverage_metrics_are_suppressed_as_noise(self, org_id):
        """Real quality defect found by inspecting a live contrast (2026-08-10): ranking purely by
        relative difference let metrics only 5 of 50 cohort members reported ("1684% higher, n=5")
        outrank a well-powered "148% higher, n=50" — sending an analyst chasing small-sample
        artifacts. A metric must be reported by at least half the cohort to appear at all."""
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import (
            ValidatedCohortComparison, build_cohort_statement, format_cohort_result,
        )

        rows_csv = ["clinician,department,metric,value"]
        for i in range(8):
            rows_csv.append(f"Dr {i},Cardiology,burnout,{10 * (i + 1)}")
            rows_csv.append(f"Dr {i},Cardiology,common,{100 - 10 * i}")
        # `rare` is reported by exactly ONE of the 4 cohort members, with a wild value — precisely
        # the shape that used to dominate the ranking.
        rows_csv.append("Dr 0,Cardiology,rare,99999")
        rows_csv.append("Dr 7,Cardiology,rare,1")
        dataset_id = await self._upload(org_id, ("\n".join(rows_csv) + "\n").encode())

        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            q = ValidatedCohortComparison(
                cohort_metric="burnout", entity_column="clinician",
                metric_name_column=dataset.metric_name_column,
                metric_value_column=dataset.metric_value_column,
                direction="lowest", cohort_size=4,
            )
            rows = (await session.execute(build_cohort_statement(q, uuid.UUID(dataset_id)))).all()

        answer = format_cohort_result(q, rows)
        assert "common" in answer          # well-covered, real difference — must appear
        assert "rare" not in answer        # 1-of-4 coverage — must be suppressed as noise


class TestValidateCohortPlan:
    def _dataset(self, **overrides):
        defaults = dict(
            dataset_id=uuid.uuid4(), tenant_id=uuid.uuid4(), display_name="T", source_filename="t.csv",
            file_hash="x", created_by="u", metric_name_column="Metric", metric_value_column="Value",
        )
        defaults.update(overrides)
        return StructuredDataset(**defaults)

    def _column(self, name, classification="non_identifying", transform="passthrough"):
        return StructuredDatasetColumn(
            dataset_id=uuid.uuid4(), column_name=name, inferred_type="string",
            classification=classification, transform_strategy=transform,
        )

    def test_rejects_a_wide_format_dataset(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_cohort_plan

        dataset = self._dataset(metric_name_column=None, metric_value_column=None)
        plan = AggregationPlan(
            can_answer=True, kind="cohort_compare", cohort_metric="x", cohort_entity_column="clinician"
        )
        assert validate_cohort_plan(plan, dataset, [self._column("clinician")], known_metric_names=None) is None

    def test_rejects_a_hallucinated_cohort_metric(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_cohort_plan

        dataset = self._dataset()
        plan = AggregationPlan(
            can_answer=True, kind="cohort_compare", cohort_metric="Not Real",
            cohort_entity_column="clinician",
        )
        result = validate_cohort_plan(
            plan, dataset, [self._column("clinician")], known_metric_names=["Pajama Time"]
        )
        assert result is None

    def test_rejects_an_unsafe_entity_column(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_cohort_plan

        dataset = self._dataset()
        plan = AggregationPlan(
            can_answer=True, kind="cohort_compare", cohort_metric="Pajama Time",
            cohort_entity_column="patient_name",
        )
        result = validate_cohort_plan(
            plan, dataset, [self._column("patient_name", "direct_identifier", "pseudonymize")],
            known_metric_names=["Pajama Time"],
        )
        assert result is None

    def test_accepts_a_provider_identifier_entity_and_clamps_size(self):
        from app.core.tabular_query_engine import MAX_COHORT_SIZE, AggregationPlan, validate_cohort_plan

        dataset = self._dataset()
        plan = AggregationPlan(
            can_answer=True, kind="cohort_compare", cohort_metric="Pajama Time",
            cohort_entity_column="Clinician Name", cohort_direction="lowest", cohort_size=99999,
        )
        result = validate_cohort_plan(
            plan, dataset, [self._column("Clinician Name", "provider_identifier", "pseudonymize")],
            known_metric_names=["Pajama Time"],
        )
        assert result is not None
        assert result.cohort_size == MAX_COHORT_SIZE
        assert result.direction == "lowest"

    def test_aggregate_kind_is_not_treated_as_a_cohort_plan(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_cohort_plan

        dataset = self._dataset()
        plan = AggregationPlan(can_answer=True, kind="aggregate", aggregate="avg", metric="Pajama Time")
        assert validate_cohort_plan(plan, dataset, [], known_metric_names=["Pajama Time"]) is None


class TestQuantitativeRetry:
    """Real reliability defect found live (2026-08-10, analyst field test): the classification call
    is NOT deterministic even at temperature=0.0 — the identical count question routed to real SQL
    on two runs and fell back to the 200-row sample on a third. For a quantitative question that
    fallback is a differently-WRONG answer, not just a vaguer one, so the same analyst asking the
    same question twice could get a real number or a fabricated one."""

    def test_marker_detection_targets_number_questions_only(self):
        from app.tools.connectors.tabular import _looks_quantitative

        for q in ["How many departments?", "Which has the highest average?", "top 5 by volume",
                  "what percentage fall below median", "show me the worst performers"]:
            assert _looks_quantitative(q), q
        for q in ["What does Chart Search Usage measure?", "Describe these rows.",
                  "Is there a relationship between X and Y?", "Show me a raw row."]:
            assert not _looks_quantitative(q), q

    async def test_declined_quantitative_question_is_retried_once(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = b"department,revenue\nCardiology,100\nOncology,200\n"
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        dataset_id = await _upload_and_wait(csv_bytes, "Retry Test", admin)

        connectors = build_default_connector_registry()
        wrapped = connectors.get("tabular")
        capability = ConnectorCapability(
            wrapped, name="data.query_uploads", title="Query uploads", description="test",
        )
        # First call declines (the observed flake), second succeeds — exactly the live pattern.
        calls = []

        async def _flaky(self, question, *, dataset, columns, known_metric_names, **_):
            calls.append(question)
            if len(calls) == 1:
                return AggregationPlan(can_answer=False)
            return AggregationPlan(can_answer=True, aggregate="count", group_by="department",
                                   order_direction="desc", limit=5)

        monkeypatch.setattr(type(wrapped._inner), "_classify_aggregation", _flaky)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "How many rows per department?"}), ctx
        )

        assert len(calls) == 2, "a declined quantitative question must be retried exactly once"
        assert "over every matching row" in result.output["answer"]

    async def test_declined_prose_question_is_never_retried(self, org_id, monkeypatch):
        """The retry must stay bounded to the case that matters — a genuinely narrative question
        carries no quantitative marker and must cost exactly one classification call, not two."""
        from app.core.tabular_query_engine import AggregationPlan

        csv_bytes = b"department,revenue\nCardiology,100\nOncology,200\n"
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        dataset_id = await _upload_and_wait(csv_bytes, "No Retry Test", admin)

        connectors = build_default_connector_registry()
        wrapped = connectors.get("tabular")
        capability = ConnectorCapability(
            wrapped, name="data.query_uploads", title="Query uploads", description="test",
        )
        calls = []

        async def _always_declines(self, question, *, dataset, columns, known_metric_names, **_):
            calls.append(question)
            return AggregationPlan(can_answer=False)

        monkeypatch.setattr(type(wrapped._inner), "_classify_aggregation", _always_declines)
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        await capability.execute(
            CapabilityRequest(payload={"question": "Describe what these rows contain."}), ctx
        )

        assert len(calls) == 1, "a prose question must not pay for a retry"


class TestCountDistinctOnLongFormat:
    """Real bug found live (2026-08-10, analyst field test): "how many clinicians, departments and
    specialties are represented?" fell back to the 200-row sample and answered "1, 1, 1" against a
    true 1146/243/73. Two causes, both fixed: the classifier prompt never said count_distinct takes
    a COLUMN (so it emitted metric=None), and validate_plan routed count_distinct through the
    long-format metric-NAME list — where a column like "Clinician Name" can never appear — making
    the entire question class structurally impossible on long-format data."""

    def _dataset(self):
        return StructuredDataset(
            dataset_id=uuid.uuid4(), tenant_id=uuid.uuid4(), display_name="T", source_filename="t.csv",
            file_hash="x", created_by="u", metric_name_column="Metric", metric_value_column="Value",
        )

    def _columns(self):
        return [
            StructuredDatasetColumn(dataset_id=uuid.uuid4(), column_name="Clinician Name",
                                    inferred_type="string", classification="provider_identifier",
                                    transform_strategy="pseudonymize"),
            StructuredDatasetColumn(dataset_id=uuid.uuid4(), column_name="Metric",
                                    inferred_type="string", classification="non_identifying",
                                    transform_strategy="passthrough"),
            StructuredDatasetColumn(dataset_id=uuid.uuid4(), column_name="Value",
                                    inferred_type="float", classification="non_identifying",
                                    transform_strategy="passthrough"),
        ]

    def test_count_distinct_targets_a_real_column_on_a_long_format_dataset(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        plan = AggregationPlan(can_answer=True, aggregate="count_distinct", metric="Clinician Name")
        result = validate_plan(
            plan, self._dataset(), self._columns(), known_metric_names=["Pajama Time"]
        )
        assert result is not None, "counting distinct clinicians must be possible on long-format data"
        assert result.value_column == "Clinician Name"
        # It must NOT have been rewritten into the long-format metric-name filter shape.
        assert not any(f.column == "Metric" for f in result.filters)

    def test_count_distinct_still_rejects_a_column_that_does_not_exist(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        plan = AggregationPlan(can_answer=True, aggregate="count_distinct", metric="Not A Column")
        assert validate_plan(plan, self._dataset(), self._columns(), known_metric_names=None) is None

    def test_count_distinct_without_a_metric_is_rejected(self):
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        plan = AggregationPlan(can_answer=True, aggregate="count_distinct", metric=None)
        assert validate_plan(plan, self._dataset(), self._columns(), known_metric_names=None) is None

    def test_numeric_ops_still_go_through_the_metric_name_list(self):
        """The fix must not have loosened the real guard for value aggregates — avg of a
        hallucinated metric name must still be rejected."""
        from app.core.tabular_query_engine import AggregationPlan, validate_plan

        plan = AggregationPlan(can_answer=True, aggregate="avg", metric="Made Up Metric")
        assert validate_plan(
            plan, self._dataset(), self._columns(), known_metric_names=["Pajama Time"]
        ) is None


class TestGroupSizeDisclosure:
    """Real analytical defect found live (2026-08-10, analyst field test): "which specialty has the
    highest average Time Outside Scheduled Hours" answered `Nutrition — 81.26`. Arithmetically
    correct, but computed from ONE clinician and presented identically to a figure backed by
    hundreds — an analyst acting on it would chase one person's schedule as a specialty pattern."""

    async def test_group_rows_report_their_own_n_and_flag_thin_groups(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import MIN_GROUP_ROWS_TO_TRUST, AggregationPlan

        # `Big` has 6 contributing rows, `Tiny` has exactly 1 — but Tiny's single value is the
        # largest, so it tops a "highest average" ranking exactly like the live failure did.
        rows = ["specialty,value"] + [f"Big,{10 + i}" for i in range(6)] + ["Tiny,999"]
        csv_bytes = ("\n".join(rows) + "\n").encode()
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        dataset_id = await _upload_and_wait(csv_bytes, "Thin Groups", admin)

        connectors = build_default_connector_registry()
        wrapped = connectors.get("tabular")
        capability = ConnectorCapability(
            wrapped, name="data.query_uploads", title="Query uploads", description="test",
        )
        monkeypatch.setattr(
            wrapped._inner, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(
                can_answer=True, kind="aggregate", aggregate="avg", metric="value",
                group_by="specialty", order_direction="desc", limit=10,
            )),
        )
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "which specialty has the highest average value?"}), ctx
        )

        answer = result.output["answer"]
        assert "(n=1)" in answer and "(n=6)" in answer, "every group must disclose its own sample size"
        assert "`Tiny`" in answer and str(MIN_GROUP_ROWS_TO_TRUST) in answer
        assert "individual cases, not group-level patterns" in answer
        # A well-covered group must NOT be dragged into the warning.
        warning = answer.split("⚠️", 1)[1]
        assert "`Big`" not in warning

    async def test_no_warning_when_every_group_is_well_covered(self, org_id, monkeypatch):
        from app.core.tabular_query_engine import AggregationPlan

        rows = ["specialty,value"] + [f"Big,{10 + i}" for i in range(6)] + [f"Also,{20 + i}" for i in range(6)]
        csv_bytes = ("\n".join(rows) + "\n").encode()
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        dataset_id = await _upload_and_wait(csv_bytes, "Fat Groups", admin)

        connectors = build_default_connector_registry()
        wrapped = connectors.get("tabular")
        capability = ConnectorCapability(
            wrapped, name="data.query_uploads", title="Query uploads", description="test",
        )
        monkeypatch.setattr(
            wrapped._inner, "_classify_aggregation",
            AsyncMock(return_value=AggregationPlan(
                can_answer=True, kind="aggregate", aggregate="avg", metric="value",
                group_by="specialty", order_direction="desc", limit=10,
            )),
        )
        ctx = CapabilityContext(tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id)
        result = await capability.execute(
            CapabilityRequest(payload={"question": "average value by specialty?"}), ctx
        )

        assert "⚠️" not in result.output["answer"]


class TestRelationshipDiscovery:
    """"What is associated with X?" — the analyst question that had no compute path at all until
    2026-08-12. Every relationship question fell through to the narration sample, which then
    asserted in prose that "each metric appears only once, so a correlation cannot be calculated"
    — false on a long-format dataset — and invented associations from single rows instead.

    Real Postgres, real uploaded dataset, real SQL.
    """

    async def _upload(self, org_id, csv_bytes):
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        return await _upload_and_wait(csv_bytes, "Relate Test", admin)

    def _long_format_csv(self):
        """40 clinicians. `rises` tracks the target exactly, `falls` inverts it, `flat` is
        constant, and `noise` zig-zags with no monotone relationship. A correct correlation must
        rank rises first, find falls negative, and report neither flat nor noise."""
        rows = ["clinician,department,metric,value"]
        for i in range(40):
            rows.append(f"Dr {i},Cardiology,burnout,{i}")
            rows.append(f"Dr {i},Cardiology,rises,{i * 3}")
            rows.append(f"Dr {i},Cardiology,falls,{100 - i}")
            rows.append(f"Dr {i},Cardiology,flat,7")
            rows.append(f"Dr {i},Cardiology,noise,{i % 2}")
        return ("\n".join(rows) + "\n").encode()

    async def _correlate(self, org_id, direction="any", csv=None, target="burnout"):
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import (
            ValidatedRelationship, build_relate_statement, format_relate_result, relate_coverage,
        )

        dataset_id = await self._upload(org_id, csv or self._long_format_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            assert dataset.metric_name_column and dataset.metric_value_column, "fixture must be long-format"
            q = ValidatedRelationship(
                target_metric=target, entity_column="clinician",
                metric_name_column=dataset.metric_name_column,
                metric_value_column=dataset.metric_value_column,
                direction=direction,
            )
            rows = (await session.execute(build_relate_statement(q, uuid.UUID(dataset_id)))).all()
            tn, ttl = await relate_coverage(session, dataset, "clinician", target)
        return q, rows, format_relate_result(q, rows, target_entities=tn, total_entities=ttl)

    async def test_perfect_monotone_relationships_are_recovered_with_the_right_sign(self, org_id):
        _, rows, answer = await self._correlate(org_id)
        by_metric = {m: (float(r), int(n)) for m, r, n in rows if r is not None}

        assert by_metric["rises"][0] == pytest.approx(1.0, abs=1e-9)
        assert by_metric["falls"][0] == pytest.approx(-1.0, abs=1e-9)
        assert by_metric["rises"][1] == 40, "every clinician reports both metrics"
        assert "**rises**" in answer and "+1.00" in answer
        assert "**falls**" in answer and "-1.00" in answer

    async def test_a_constant_metric_correlates_with_nothing_rather_than_perfectly(self, org_id):
        """A zero-variance metric has an undefined correlation. Postgres `corr` returns NULL for
        it; the formatter must drop it rather than render "None" or coerce it to 0."""
        _, rows, answer = await self._correlate(org_id)
        flat = [r for m, r, _ in rows if m == "flat"]
        assert flat and flat[0] is None
        assert "flat" not in answer

    async def test_a_non_monotone_metric_is_not_reported_as_a_relationship(self, org_id):
        """`noise` alternates 0,1,0,1 against a strictly increasing target — a real dataset's
        "looks plausible but isn't" case. Its rank correlation is near zero and MIN_ABS_RHO must
        keep it out of an analyst's list."""
        _, rows, answer = await self._correlate(org_id)
        noise = {m: float(r) for m, r, _ in rows if m == "noise" and r is not None}
        assert abs(noise["noise"]) < 0.2
        assert "**noise**" not in answer

    async def test_thin_pairings_never_produce_a_coefficient(self, org_id):
        """MIN_PAIRS_FOR_CORRELATION. A metric two entities share can show rho 1.0 and mean
        nothing — precisely the spurious finding an analyst would then go and investigate."""
        from app.core.tabular_query_engine import MIN_PAIRS_FOR_CORRELATION

        rows_csv = ["clinician,department,metric,value"]
        for i in range(40):
            rows_csv.append(f"Dr {i},Cardiology,burnout,{i}")
            rows_csv.append(f"Dr {i},Cardiology,rises,{i * 3}")
        # `rare` is perfectly correlated with burnout but shared by only 3 clinicians.
        for i in range(3):
            rows_csv.append(f"Dr {i},Cardiology,rare,{i * 100}")
        _, rows, answer = await self._correlate(
            org_id, csv=("\n".join(rows_csv) + "\n").encode()
        )
        assert MIN_PAIRS_FOR_CORRELATION > 3
        assert "rare" not in answer
        assert not [m for m, *_ in rows if m == "rare"], "SQL must not even return it"

    async def test_partial_coverage_of_the_target_is_disclosed(self, org_id):
        """Found on Epic Signal: `Time Outside Scheduled Hours` is reported by 784 of 1,147
        clinicians, so "what relates to after-hours work" silently meant "among the 68% who record
        any". The missing third is not a random sample and the answer must say so."""
        rows_csv = ["clinician,department,metric,value"]
        for i in range(100):
            rows_csv.append(f"Dr {i},Cardiology,rises,{i * 3}")
            if i < 40:  # enough to correlate, but a minority of the population
                rows_csv.append(f"Dr {i},Cardiology,burnout,{i}")
        _, _, answer = await self._correlate(
            org_id, csv=("\n".join(rows_csv) + "\n").encode()
        )
        assert "**rises**" in answer, "40 shared entities is enough to correlate"
        assert "subpopulation" in answer
        assert "40 of 100" in answer

    async def test_partial_coverage_is_disclosed_even_when_nothing_correlates(self, org_id):
        """"Nothing relates to X" is the more dangerous of the two outcomes to leave undisclosed:
        it reads as a settled negative finding about the whole population when it is a finding
        about whoever happens to report X. Caught by this class's own coverage test."""
        rows_csv = ["clinician,department,metric,value"]
        for i in range(100):
            rows_csv.append(f"Dr {i},Cardiology,unrelated,{i * 3}")
            if i < 40:
                rows_csv.append(f"Dr {i},Cardiology,burnout,{i % 2}")
        _, _, answer = await self._correlate(
            org_id, csv=("\n".join(rows_csv) + "\n").encode()
        )
        assert "nothing here moves with it" in answer
        assert "subpopulation" in answer and "40 of 100" in answer

    async def test_ties_are_rank_averaged_not_ordered_arbitrarily(self, org_id):
        """Most metrics in a real dataset are zero for most entities, so tie handling is not a
        detail. With naive `rank()`, two metrics that are constant-then-rising in the SAME places
        would score against each other in arbitrary row order; tie-averaged ranks make the
        coefficient reproducible and correct."""
        rows_csv = ["clinician,department,metric,value"]
        for i in range(40):
            # Both metrics are 0 for the first 20 and then rise together — heavy tie block.
            v = 0 if i < 20 else (i - 19)
            rows_csv.append(f"Dr {i},Cardiology,burnout,{v}")
            rows_csv.append(f"Dr {i},Cardiology,rises,{v * 5}")
        _, rows, _ = await self._correlate(
            org_id, csv=("\n".join(rows_csv) + "\n").encode()
        )
        rho = {m: float(r) for m, r, _ in rows if r is not None}["rises"]
        # Identical rank vectors (including the shared 20-wide tie block) => exactly 1.0.
        assert rho == pytest.approx(1.0, abs=1e-9)

    async def test_nothing_related_says_so_instead_of_inventing_something(self, org_id):
        """Uncertainty is a correct answer. When no metric clears the threshold the answer must
        state that as a finding, not fall back to the strongest weak coefficient."""
        rows_csv = ["clinician,department,metric,value"]
        for i in range(40):
            rows_csv.append(f"Dr {i},Cardiology,burnout,{i}")
            rows_csv.append(f"Dr {i},Cardiology,noise,{i % 2}")
        _, _, answer = await self._correlate(
            org_id, csv=("\n".join(rows_csv) + "\n").encode()
        )
        assert "nothing here moves with it" in answer

    def test_entity_candidates_exclude_the_metric_carriers_and_float_columns(self):
        """Pure ordering logic, no DB. The resolver ranks these by distinct count, so anything
        that must never win has to be absent from the list rather than merely unlikely: the
        long-format metric-NAME and metric-VALUE carriers (grouping by either is nonsense), and
        float columns, whose thousands of distinct values would win a cardinality contest while
        naming no entity at all — on Epic Signal, `Value` has 56,715 distinct values against the
        true entity's 1,147."""
        from app.core.tabular_query_engine import entity_column_candidates

        def col(name, type_, classification, transform):
            c = StructuredDatasetColumn(
                dataset_id=uuid.uuid4(), column_name=name, inferred_type=type_,
                classification=classification, transform_strategy=transform,
            )
            return c

        columns = [
            col("EMP CID", "integer", "provider_identifier", "pseudonymize"),
            col("Department", "string", "non_identifying", "passthrough"),
            col("Metric", "string", "non_identifying", "passthrough"),
            col("Value", "float", "non_identifying", "passthrough"),
            col("Patient MRN", "string", "patient_identifier", "pseudonymize"),
        ]
        dataset = StructuredDataset(
            dataset_id=uuid.uuid4(), tenant_id=uuid.uuid4(), display_name="x",
            source_filename="x.csv", file_hash="h", created_by="t",
            metric_name_column="Metric", metric_value_column="Value",
        )
        candidates = entity_column_candidates(columns, dataset)

        assert candidates[0] == "EMP CID", "a provider identifier IS the entity — it ranks first"
        assert "Metric" not in candidates and "Value" not in candidates
        assert "Patient MRN" not in candidates, "not group-safe"
        assert "Department" in candidates, "a coarse column is still a fallback candidate"

    async def test_no_correlation_is_computed_when_nothing_is_fine_grained_enough(self, org_id):
        """A real limit, asserted rather than papered over. On this fixture `clinician` takes the
        fail-closed `unclassified`/`pseudonymize` default, so it is not group-safe and the only
        remaining candidate is `department` — one distinct value. Correlating "per department"
        across a single department would produce a real coefficient over one point and present it
        with the same confidence as one over a thousand, so the resolver returns nothing and the
        question falls through to a path that discloses its own limits.

        The fix for THIS is a better PHI classification of the entity column, not a looser
        correlation guard — widening `_is_group_safe` to make an analysis possible is exactly the
        trade this codebase does not make."""
        from app.core.database import async_session as real_session, async_session as sf
        from app.models.structured_dataset import StructuredDatasetColumn as Col
        from sqlalchemy import select as sa_select
        from app.tools.connectors.tabular import TabularConnector

        dataset_id = await self._upload(org_id, self._long_format_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            columns = list(
                (await session.execute(
                    sa_select(Col).where(Col.dataset_id == uuid.UUID(dataset_id))
                )).scalars()
            )
        clinician = next(c for c in columns if c.column_name == "clinician")
        assert clinician.transform_strategy == "pseudonymize", "fixture premise"
        assert await TabularConnector._resolve_entity_column(sf, dataset, columns) is None

    async def test_an_unknown_target_metric_is_still_refused(self, org_id):
        """Deriving the entity column must not soften the check that matters: a target metric that
        isn't in the dataset has to fail, or the correlation is against nothing."""
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import AggregationPlan, validate_relate_plan
        from app.models.structured_dataset import StructuredDatasetColumn as Col
        from sqlalchemy import select as sa_select

        dataset_id = await self._upload(org_id, self._long_format_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            columns = list(
                (await session.execute(
                    sa_select(Col).where(Col.dataset_id == uuid.UUID(dataset_id))
                )).scalars()
            )

        plan = AggregationPlan(can_answer=True, kind="relate", target_metric="not_a_real_metric")
        assert validate_relate_plan(
            plan, dataset, columns, known_metric_names=["burnout", "rises"]
        ) is None

    def _confounded_csv(self):
        """A textbook confound, built so the control has something real to do.

        `size` is the confounder. `target` is driven by size AND by an independent component
        `extra`. `spurious` is a pure function of size, so its strong raw correlation with the
        target exists ONLY through size and must collapse when size is held constant. `genuine`
        is that independent component, so it must survive. A first draft made `target` an exact
        multiple of `size`, which made target and size perfectly collinear — every partial
        correlation was then mathematically undefined and nothing could survive by construction.
        """
        rows = ["clinician,department,metric,value"]
        for i in range(60):
            size = i + 1
            extra = (i * 17) % 60  # varies independently of i
            rows.append(f"Dr {i},Cardiology,size,{size}")
            rows.append(f"Dr {i},Cardiology,target,{size * 2 + extra * 3}")
            # Strongly but not PERFECTLY driven by size: a metric that is an exact function of
            # the confounder has an undefined partial (nothing left to hold constant), which is a
            # different outcome from collapsing — `pure_size` below covers that branch.
            rows.append(f"Dr {i},Cardiology,spurious,{size * 5 + (i * 29) % 40}")
            rows.append(f"Dr {i},Cardiology,pure_size,{size * 5}")
            rows.append(f"Dr {i},Cardiology,genuine,{extra}")
        return ("\n".join(rows) + "\n").encode()

    async def _controlled(self, org_id, control, csv=None, target="target"):
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import (
            ValidatedRelationship, build_relate_statement, format_relate_result, relate_coverage,
        )

        dataset_id = await self._upload(org_id, csv or self._confounded_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            q = ValidatedRelationship(
                target_metric=target, entity_column="clinician",
                metric_name_column=dataset.metric_name_column,
                metric_value_column=dataset.metric_value_column,
                direction="any", control_metric=control,
            )
            rows = (await session.execute(build_relate_statement(q, uuid.UUID(dataset_id)))).all()
            tn, ttl = await relate_coverage(session, dataset, "clinician", target)
        return q, rows, format_relate_result(q, rows, target_entities=tn, total_entities=ttl)

    async def test_a_confound_collapses_when_the_confounder_is_held_constant(self, org_id):
        """The whole point of the control. `spurious` is a perfect monotone partner of the target
        BECAUSE both are multiples of `size`; partialling `size` out must destroy it."""
        from app.core.tabular_query_engine import _partial_rho

        _, rows, answer = await self._controlled(org_id, control="size")
        by_metric = {r[0]: r for r in rows}

        row = by_metric["spurious"]
        raw, partial = float(row[1]), _partial_rho(row[1], row[3], row[4])
        assert abs(raw) > 0.4, "the spurious relationship is strong before the control"
        assert partial is not None and abs(partial) < abs(raw) * 0.5, (
            f"size must explain it away: raw {raw:.3f} -> partial {partial:.3f}"
        )
        assert "spurious" in answer
        # Reported as explained away, not as a surviving finding.
        line = next(ln for ln in answer.splitlines() if "**spurious**" in ln)
        assert "explained by the control" in line or "was the control" in line

    async def test_a_metric_identical_to_the_control_is_undefined_not_collapsed(self, org_id):
        """`pure_size` IS the confounder rescaled. There is nothing left to hold constant, so the
        partial correlation is undefined — reporting 0.0 there would claim the relationship was
        tested and destroyed, when it was never testable."""
        from app.core.tabular_query_engine import _partial_rho

        _, rows, answer = await self._controlled(org_id, control="size")
        row = {r[0]: r for r in rows}["pure_size"]
        assert _partial_rho(row[1], row[3], row[4]) is None
        line = next(ln for ln in answer.splitlines() if "**pure_size**" in ln)
        assert "control undefined here" in line

    async def test_a_real_relationship_survives_the_control(self, org_id):
        _, rows, answer = await self._controlled(org_id, control="size")
        assert "genuine" in answer
        line = next(ln for ln in answer.splitlines() if "**genuine**" in ln)
        assert "essentially unchanged" in line or "weakened but holds" in line

    async def test_the_control_answer_never_silently_repeats_the_raw_one(self, org_id):
        """The failure this capability exists to prevent: three consecutive "could it just be X?"
        challenges each returned the identical uncontrolled table, which reads as confirmation of
        the finding the analyst was trying to break."""
        _, _, controlled = await self._controlled(org_id, control="size")
        _, _, uncontrolled = await self._correlate(org_id, csv=self._confounded_csv(), target="target")

        assert controlled != uncontrolled
        assert "held constant" in controlled and "held constant" not in uncontrolled
        assert "Verdict:" in controlled

    async def test_controlling_for_something_absent_degrades_to_the_honest_raw_answer(self, org_id):
        """An unknown control must not fail the whole question — the uncontrolled relationship is
        still true, and returning it (without the control language that would imply a check
        happened) beats returning nothing."""
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import AggregationPlan, validate_relate_plan
        from app.models.structured_dataset import StructuredDatasetColumn as Col
        from sqlalchemy import select as sa_select

        dataset_id = await self._upload(org_id, self._confounded_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            columns = list((await session.execute(
                sa_select(Col).where(Col.dataset_id == uuid.UUID(dataset_id))
            )).scalars())

        plan = AggregationPlan(
            can_answer=True, kind="relate", target_metric="target",
            cohort_entity_column="department", control_metric="not_a_real_metric",
        )
        validated = validate_relate_plan(
            plan, dataset, columns, known_metric_names=["target", "size", "spurious", "genuine"]
        )
        assert validated is not None
        assert validated.control_metric is None, "unknown control dropped, question still answered"

    async def test_a_metric_cannot_be_partialled_out_of_itself(self, org_id):
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import AggregationPlan, validate_relate_plan
        from app.models.structured_dataset import StructuredDatasetColumn as Col
        from sqlalchemy import select as sa_select

        dataset_id = await self._upload(org_id, self._confounded_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            columns = list((await session.execute(
                sa_select(Col).where(Col.dataset_id == uuid.UUID(dataset_id))
            )).scalars())

        plan = AggregationPlan(
            can_answer=True, kind="relate", target_metric="target",
            cohort_entity_column="department", control_metric="target",
        )
        validated = validate_relate_plan(
            plan, dataset, columns, known_metric_names=["target", "size"]
        )
        assert validated is not None and validated.control_metric is None

    def test_partial_rho_is_undefined_rather_than_wrong_at_the_degenerate_case(self):
        """A control perfectly correlated with either side leaves nothing to partial out. The
        formula's denominator is zero there; returning a number would be inventing one."""
        from app.core.tabular_query_engine import _partial_rho

        assert _partial_rho(0.8, 1.0, 0.5) is None
        assert _partial_rho(0.8, 0.5, -1.0) is None
        assert _partial_rho(0.8, None, 0.5) is None
        assert _partial_rho(0.6, 0.0, 0.0) == pytest.approx(0.6)

    def test_the_verdict_wording_tracks_the_arithmetic(self):
        from app.core.tabular_query_engine import _confounding_verdict

        assert _confounding_verdict(0.8, 0.79)[0] == "survives"
        assert _confounding_verdict(0.8, 0.2)[0] == "collapses"
        assert _confounding_verdict(0.8, -0.3)[0] == "collapses"
        assert _confounding_verdict(-0.8, -0.75)[0] == "survives"

    def _wide_csv(self):
        """Wide format: one row IS the entity. `driver` moves the outcome, `decoy` is a plausible
        column with no monotone link, `confounder` drives both the outcome and `via_confounder`."""
        rows = ["route_id,hub,outcome,driver,decoy,confounder,via_confounder"]
        for i in range(60):
            conf = i % 12
            outcome = round(0.5 + i * 0.006 - conf * 0.01, 4)
            rows.append(
                f"R{i},Depot {i % 3},{outcome},{i * 2},{(i * 37) % 11},{conf},{conf * 5 + (i % 7) * 3}"
            )
        return ("\n".join(rows) + "\n").encode()

    async def _wide_relate(self, org_id, target="outcome", control=None):
        from app.core.database import async_session as real_session
        from app.core.tabular_query_engine import (
            AggregationPlan, build_relate_statement, format_relate_result,
            relate_coverage, validate_relate_plan,
        )
        from app.models.structured_dataset import StructuredDatasetColumn as Col
        from sqlalchemy import select as sa_select

        dataset_id = await self._upload(org_id, self._wide_csv())
        async with real_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            assert not dataset.metric_name_column, "fixture must be WIDE format"
            columns = list((await session.execute(
                sa_select(Col).where(Col.dataset_id == uuid.UUID(dataset_id))
            )).scalars())
            plan = AggregationPlan(
                can_answer=True, kind="relate", target_metric=target, control_metric=control,
            )
            q = validate_relate_plan(plan, dataset, columns, known_metric_names=None)
            assert q is not None, "a wide dataset must be correlatable"
            rows = (await session.execute(build_relate_statement(q, uuid.UUID(dataset_id)))).all()
            tn, ttl = await relate_coverage(session, dataset, q.entity_column, target)
        return q, rows, format_relate_result(q, rows, target_entities=tn, total_entities=ttl)

    async def test_a_wide_dataset_is_correlatable_without_a_pivot(self, org_id):
        """Supporting only long format was a real generalization failure, not a boundary: Epic
        Signal and DHIS2 happen to be long, while most operational exports are wide, and on those
        the entire relationship capability was silently unavailable."""
        _, rows, answer = await self._wide_relate(org_id)
        by_metric = {m: float(r) for m, r, _ in rows if r is not None}

        assert by_metric["driver"] > 0.5, "the real driver must be found"
        assert abs(by_metric["decoy"]) < 0.2, "the plausible decoy must not be"
        assert "**driver**" in answer and "**decoy**" not in answer
        assert "per ``" not in answer, "no empty entity label on a wide dataset"

    async def test_the_wide_and_long_paths_share_their_statistics(self, org_id):
        """One implementation, two shapes. The tie-averaging and partial-correlation inputs are
        the parts most likely to be subtly wrong, so they must not be written twice."""
        import inspect
        from app.core import tabular_query_engine as engine

        source = inspect.getsource(engine.build_relate_statement)
        assert source.count("_rank_and_correlate") == 2, "both formats route through the same code"

    async def test_a_wide_confounder_is_partialled_out_correctly(self, org_id):
        _, rows, answer = await self._wide_relate(org_id, control="confounder")
        from app.core.tabular_query_engine import _partial_rho

        row = {r[0]: r for r in rows}["via_confounder"]
        raw, partial = float(row[1]), _partial_rho(row[1], row[3], row[4])
        assert partial is not None
        assert abs(partial) < abs(raw), "holding the confounder constant must weaken it"
        assert "Verdict:" in answer and "held constant" in answer

    def test_both_signs_are_reported_for_a_higher_than_question(self):
        """Asked "what is associated with a HIGHER on-time delivery rate?", a positive-only filter
        returned 1 of 9 real relationships and hid the strongest (rho -0.72) purely because its
        sign was negative. What rises with a metric and what falls with it are both associations
        with it."""
        from app.core.tabular_query_engine import ValidatedRelationship, format_relate_result

        q = ValidatedRelationship(
            target_metric="outcome", entity_column="", metric_name_column="",
            metric_value_column="", wide_columns=["a", "b"], direction="positive",
        )
        answer = format_relate_result(q, [("a", 0.6, 100), ("b", -0.8, 100)])
        assert "**a**" in answer and "**b**" in answer
        assert "-0.80" in answer

    def test_challenge_questions_are_recognised_deterministically(self):
        from app.tools.connectors.tabular import _challenges_a_relationship

        for q in [
            "Could that just be because some people have heavier workloads than others? Check.",
            "Does the pattern still hold when you compare people doing roughly similar amounts of work?",
            "Could that just be explained by how many parcels each route handles?",
            "Is that just workload?",
            "Is there another factor that explains it better?",
        ]:
            assert _challenges_a_relationship(q), q
        for q in [
            "What is associated with a higher on time delivery rate?",
            "How many routes are there?",
            "What stands out as unusual in this data?",
        ]:
            assert not _challenges_a_relationship(q), q


class TestMeaningQuestionsReachTheSemanticEngine:
    """Asked whether `delay_minutes_saved` was good or bad, the prose narrator answered "because
    the field is named 'minutes saved', a larger value means more time was saved" — reasoning from
    the name and saying so, while the evidence against it (rho -0.41 against the outcome) sat in
    the same conversation. Asked what an implicit-denominator field represented, it invented a
    denominator of 11 (half the true 22, because every even numerator also divides by 11), printed
    "3.5 / 11" for the odd ones without noticing that refuted it, and then fabricated a meaning
    for it. Both questions were routed to narration, which can only read names."""

    def test_meaning_questions_are_recognised(self):
        from app.tools.connectors.tabular import _asks_what_a_metric_means

        for q in [
            "What does depot_utilisation actually represent? Its meaning isn't obvious to me.",
            "What does Pajama Time mean?",
            "Is delay_minutes_saved a good thing or a bad thing?",
            "Are there any measures here whose meaning isn't obvious from the name alone?",
            "What is first_scan_ratio measuring?",
        ]:
            assert _asks_what_a_metric_means(q), q

    def test_computational_questions_are_not_diverted(self):
        """The semantic path must not swallow questions that want a number — those have a real
        compute path and a meaning answer would be a strictly worse response."""
        from app.tools.connectors.tabular import _asks_what_a_metric_means

        for q in [
            "What is the average on_time_delivery_rate by hub?",
            "How many routes are there?",
            "What is associated with a higher on time delivery rate?",
            "Which hub has the worst first_scan_ratio?",
            "Could that just be explained by how many parcels each route handles?",
        ]:
            assert not _asks_what_a_metric_means(q), q
