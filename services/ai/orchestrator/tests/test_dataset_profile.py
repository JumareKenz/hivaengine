"""
Real-Postgres tests for `app/core/dataset_profile.py` and the value-level grounding it puts into
`data.schema_uploads`.

The defect these lock down: asked to explain an uploaded dataset, the system used to receive
column names, inferred types and PHI classifications and nothing else — and answered by inventing
plausible content for columns it had never looked at ("Service Area, e.g. North Campus / Urgent
Care" for a column holding exactly one value; "Metric, e.g. Medication Reconciliation" for a
dataset containing no such metric). A description that is confidently wrong about data the reader
cannot check is worse than one that admits ignorance, so the schema now carries the real values.

Two properties matter and are tested as a pair, because a fix that supplied grounding by leaking
identifiers would be a worse bug than the one it replaced:

  * non-identifying columns disclose their actual values, and
  * identifier columns disclose their cardinality and nothing else.
"""

import uuid

import pytest
from sqlalchemy import select

from app.core.database import async_session
from app.core.dataset_profile import (
    CONTINUOUS_CARDINALITY,
    MAX_METRIC_NAMES,
    MAX_VALUES_PER_COLUMN,
    build_profile,
    clear_cache,
    dataset_description,
    field_payloads,
    get_profile,
)
from app.core.dataset_queries import list_dataset_row_data
from app.core.graph_state import UserContext
from app.fabric.connector_capability import ConnectorCapability  # noqa: F401  (registry import parity)
from app.fabric.registry import build_default_connector_registry
from app.fabric.schema_capability import SchemaCapability, SchemaField
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn
from shared.fabric.contracts import CapabilityContext, CapabilityRequest
from tests.test_tabular_connector import _upload_and_wait, org_id  # noqa: F401  (fixture reuse)

pytestmark = pytest.mark.asyncio


async def _load(dataset_id: str):
    async with async_session() as session:
        dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
        columns = (
            await session.execute(
                select(StructuredDatasetColumn).where(
                    StructuredDatasetColumn.dataset_id == dataset.dataset_id
                )
            )
        ).scalars().all()
        clear_cache()
        profile = await build_profile(session, dataset, list(columns))
    return dataset, list(columns), profile


async def _upload(org, csv_bytes, display_name="Profile Test"):
    admin = UserContext(user_id="admin-1", tenant_id=org, roles=["org_admin"])
    return await _upload_and_wait(csv_bytes, display_name, admin)


class TestValueGrounding:
    async def test_low_cardinality_dimension_lists_every_real_value(self, org_id):
        """The whole point: a reader of the schema learns what the column actually contains."""
        csv_bytes = (
            b"department,widgets\n"
            b"North,10\nNorth,12\nSouth,8\nSouth,9\nEast,4\n"
        )
        dataset_id = await _upload(org_id, csv_bytes)
        _, _, profile = await _load(dataset_id)

        department = profile.by_name("department")
        assert department is not None
        assert department.distinct_count == 3
        assert set(department.values) == {"North", "South", "East"}
        assert department.values_truncated is False
        # Frequency order, not alphabetical — a truncated list must be the representative part.
        assert department.values[0] == "North"

    async def test_single_valued_column_is_reported_as_single_valued(self, org_id):
        """The exact shape that produced invented examples: one distinct value across every row.

        Nothing in a name-and-type schema distinguishes this from a rich dimension, so a reader
        with no grounding will illustrate it with variety that does not exist.
        """
        csv_bytes = b"service area,units\nUTHEALTH,5\nUTHEALTH,6\nUTHEALTH,7\n"
        dataset_id = await _upload(org_id, csv_bytes)
        _, _, profile = await _load(dataset_id)

        site = profile.by_name("service area")
        assert site.distinct_count == 1
        assert site.values == ("UTHEALTH",)
        assert "1 distinct" in site.stats_line()

    async def test_high_cardinality_dimension_is_truncated_and_says_so(self, org_id):
        header = b"department,amount\n"
        body = b"".join(f"Dept {i:03d},{i}\n".encode() for i in range(MAX_VALUES_PER_COLUMN + 25))
        dataset_id = await _upload(org_id, header + body)
        _, _, profile = await _load(dataset_id)

        code = profile.by_name("department")
        assert code.distinct_count == MAX_VALUES_PER_COLUMN + 25
        assert len(code.values) == MAX_VALUES_PER_COLUMN
        assert code.values_truncated is True
        # Truncation must be visible in the text a model reads, not only in a boolean.
        assert f"of {code.distinct_count} by frequency" in code.describe()

    async def test_numeric_column_reports_real_statistics_not_an_excerpt(self, org_id):
        csv_bytes = b"department,score\nA,0\nA,0\nA,10\nB,20\nB,30\n"
        dataset_id = await _upload(org_id, csv_bytes)
        _, _, profile = await _load(dataset_id)

        score = profile.by_name("score")
        assert score.numeric is not None
        assert score.numeric.minimum == 0
        assert score.numeric.maximum == 30
        assert score.numeric.mean == pytest.approx(12.0)
        assert score.numeric.median == pytest.approx(10.0)
        # Zero-heaviness is a data-quality fact that changes how a mean should be read, so it is
        # stated rather than left for the reader to discover.
        assert score.numeric.zero_count == 2
        assert "exactly 0" in score.stats_line()

    async def test_blank_cells_are_counted(self, org_id):
        csv_bytes = b"department,score\nA,1\n,2\nB,3\n,4\n"
        dataset_id = await _upload(org_id, csv_bytes)
        _, _, profile = await _load(dataset_id)

        grade = profile.by_name("department")
        assert grade.blank_count == 2
        assert "2 blank" in grade.stats_line()


class TestPhiPosture:
    async def test_identifier_columns_disclose_cardinality_but_never_values(self, org_id):
        """Grounding must not be bought with disclosure.

        The stored values are already pseudonymous tokens, so listing them would leak no name —
        but it would hand back a ready-made linkage key for no analytical gain, so the profile
        withholds them and says that it did.
        """
        csv_bytes = (
            b"provider name,specialty,visits\n"
            b"Dr Alice Adeyemi,Cardiology,10\n"
            b"Dr Bola Chen,Cardiology,12\n"
            b"Dr Cara Diallo,Neurology,7\n"
        )
        dataset_id = await _upload(org_id, csv_bytes)
        _, columns, profile = await _load(dataset_id)

        provider = profile.by_name("provider name")
        assert provider.classification != "non_identifying", "fixture must exercise a protected column"
        assert provider.values == ()
        assert provider.distinct_count == 3
        assert "withheld" in provider.stats_line()

        rendered = provider.describe()
        for leaked in ("Alice", "Adeyemi", "Bola", "Chen", "Cara", "Diallo", "phi_tok_"):
            assert leaked not in rendered

        # ...while an unprotected peer column in the same dataset is still fully grounded.
        specialty = profile.by_name("specialty")
        assert set(specialty.values) == {"Cardiology", "Neurology"}

    async def test_withholding_is_fail_closed_for_unclassified_columns(self, org_id):
        """Anything not explicitly non-identifying is withheld, so a classification gap can never
        become a disclosure by default."""
        from app.core.dataset_profile import _discloses_values

        class _Column:
            classification = "unclassified"
            transform_strategy = "pseudonymize"

        discloses, reason = _discloses_values(_Column())
        assert discloses is False
        assert "unclassified" in reason


class TestLongFormatVocabulary:
    async def test_metric_column_gets_the_full_inventory_budget(self, org_id):
        """In a long-format dataset the metric column is the measure vocabulary, not a dimension.

        Truncating it to a dimension's budget is what made a 385-metric dataset look like it had a
        handful, and left "which metrics exist?" — the commonest analytical question asked of such
        a dataset — answerable only by guesswork.
        """
        assert MAX_METRIC_NAMES > MAX_VALUES_PER_COLUMN

        rows = [b"department,metric,value\n"]
        n_metrics = MAX_VALUES_PER_COLUMN + 40
        for i in range(n_metrics):
            rows.append(f"E1,Metric {i:03d},{i}\n".encode())
        dataset_id = await _upload(org_id, b"".join(rows), display_name="Long Format Profile")

        dataset, _, profile = await _load(dataset_id)
        if not dataset.metric_name_column:
            pytest.skip("dataset vocabulary detection unavailable in this environment")

        metric = profile.by_name(dataset.metric_name_column)
        assert metric.distinct_count == n_metrics
        # Every metric name, not the dimension-sized excerpt.
        assert len(metric.values) == n_metrics
        assert metric.values_truncated is False
        assert profile.metric_names == metric.values

    async def test_entity_description_states_the_long_format_shape(self, org_id):
        rows = [b"department,metric,value\n"]
        for i in range(6):
            rows.append(f"E{i},Throughput,{i}\n".encode())
            rows.append(f"E{i},Latency,{i * 2}\n".encode())
        dataset_id = await _upload(org_id, b"".join(rows), display_name="Long Format Shape")

        dataset, _, profile = await _load(dataset_id)
        description = dataset_description(profile, dataset)
        assert str(profile.row_count) in description
        if dataset.metric_name_column:
            assert "one entity-metric pair" in description
            assert "2 distinct metrics" in description


class TestSchemaCapabilityIntegration:
    async def test_schema_uploads_returns_grounding_the_caller_can_rely_on(self, org_id):
        """End to end through the real capability the planner actually calls."""
        csv_bytes = (
            b"department,widgets\n"
            b"North,10\nNorth,12\nSouth,8\nEast,4\n"
        )
        dataset_id = await _upload(org_id, csv_bytes)

        connectors = build_default_connector_registry()
        capability = SchemaCapability(
            connectors.get("tabular"),
            name="data.schema_uploads",
            title="Describe an uploaded dataset's schema",
            description="test",
        )
        ctx = CapabilityContext(
            tenant_id=org_id, user_id="admin-1", roles=["org_admin"], connection_id=dataset_id
        )
        result = await capability.execute(CapabilityRequest(payload={}), ctx)

        assert result.success is True
        fields = result.output["entities"][0]["fields"]
        department = next(f for f in fields if f["name"] == "department")
        assert set(department["values"]) == {"North", "South", "East"}
        assert department["distinct_count"] == 3
        assert "3 distinct" in department["profile"]

    async def test_schema_field_keeps_profile_and_values_from_being_stated_twice(self, org_id):
        """`profile` is the statistics line; `values` is the enumeration. Emitting the value list
        inside both would double the cost of the dataset's whole vocabulary for no added meaning."""
        csv_bytes = b"department,widgets\nNorth,10\nSouth,8\n"
        dataset_id = await _upload(org_id, csv_bytes)
        _, _, profile = await _load(dataset_id)

        payloads = field_payloads(profile)
        department = next(p for p in payloads if p["name"] == "department")
        assert "North" in department["values"]
        assert "North" not in department["profile"]
        # The combined form is still available for callers that want one string.
        assert "North" in profile.by_name("department").describe()

        validated = [SchemaField.model_validate(p) for p in payloads]
        assert any(f.values for f in validated), "grounding must survive SchemaField validation"


class TestProfileCaching:
    async def test_profile_is_cached_per_dataset(self, org_id):
        """Ingested rows are immutable, so paying for a full scan more than once is waste."""
        csv_bytes = b"department,widgets\nNorth,10\nSouth,8\n"
        dataset_id = await _upload(org_id, csv_bytes)

        async with async_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            columns = (
                await session.execute(
                    select(StructuredDatasetColumn).where(
                        StructuredDatasetColumn.dataset_id == dataset.dataset_id
                    )
                )
            ).scalars().all()
            clear_cache()
            first = await get_profile(session, dataset, list(columns))
            second = await get_profile(session, dataset, list(columns))

        assert first is second
        clear_cache()


class TestContinuousColumns:
    async def test_continuous_threshold_is_below_the_metric_budget(self):
        """A guard on the constants themselves: if the continuous cut-off ever drops below the
        metric budget, a large-but-legitimate metric vocabulary would be silently dropped rather
        than listed, quietly recreating the bug this module exists to prevent."""
        assert CONTINUOUS_CARDINALITY >= MAX_METRIC_NAMES


class TestRepresentativeSampling:
    """A sample that is the file's opening is not a sample of the file.

    Live (2026-08-10, analyst field test): the first 200 rows of a 151,244-row Epic Signal upload
    held 2 of its 1,146 clinicians, because a long-format export is written entity by entity. Four
    narrative answers then described those two people as though describing the health system — one
    concluding the dataset held no information about high performers at all.
    """

    async def _long_format(self, org, entities=40, metrics=10):
        rows = [b"clinician name,metric,value\n"]
        for e in range(entities):
            for m in range(metrics):
                rows.append(f"Dr Person {e:03d},Metric {m},{e * 10 + m}\n".encode())
        return await _upload(org, b"".join(rows), display_name="Sampling Test")

    async def test_the_sample_spans_the_whole_dataset_not_its_opening(self, org_id):
        from app.core.dataset_queries import sample_dataset_rows

        dataset_id = await self._long_format(org_id)  # 400 rows, 40 entities, grouped by entity
        async with async_session() as session:
            sampled, total = await sample_dataset_rows(session, uuid.UUID(dataset_id), 40)
            first_n = await list_dataset_row_data(session, uuid.UUID(dataset_id), 40)

        assert total == 400
        assert len(sampled) == 40
        sampled_entities = {r["clinician name"] for r in sampled}
        opening_entities = {r["clinician name"] for r in first_n}
        # The opening covers a handful of entities; an even spread covers most of them.
        assert len(opening_entities) <= 4
        assert len(sampled_entities) >= 20, (
            f"a spread sample of 40 rows covered only {len(sampled_entities)} entities"
        )

    async def test_sampling_is_deterministic(self, org_id):
        """A caveated answer must be reproducible — the same question twice cannot quietly rest on
        different rows."""
        from app.core.dataset_queries import sample_dataset_rows

        dataset_id = await self._long_format(org_id)
        async with async_session() as session:
            first, _ = await sample_dataset_rows(session, uuid.UUID(dataset_id), 25)
            second, _ = await sample_dataset_rows(session, uuid.UUID(dataset_id), 25)
        assert first == second

    async def test_a_small_dataset_is_returned_whole(self, org_id):
        from app.core.dataset_queries import sample_dataset_rows

        dataset_id = await _upload(org_id, b"department,score\nA,1\nB,2\nC,3\n")
        async with async_session() as session:
            rows, total = await sample_dataset_rows(session, uuid.UUID(dataset_id), 200)
        assert total == 3
        assert len(rows) == 3

    async def test_entity_coverage_counts_distinct_entities_in_the_sample(self):
        from app.core.dataset_queries import sample_entity_coverage

        rows = [{"Clinician Name": "a"}, {"Clinician Name": "a"}, {"Clinician Name": "b"}]
        assert sample_entity_coverage(rows, "Clinician Name") == 2
        assert sample_entity_coverage(rows, None) is None

    async def test_the_caveat_states_entity_coverage_not_only_row_count(self):
        """The row count alone reads as a modest limitation; the entity count is the warning."""
        from app.tools.connectors.tabular import _SAMPLE_CAVEAT_TEMPLATE, _coverage_clause

        rows = [{"Clinician Name": f"c{i}"} for i in range(37)]
        caveat = _SAMPLE_CAVEAT_TEMPLATE.format(
            sample_size=200, total_rows=151244,
            coverage=_coverage_clause(rows, "Clinician Name", 1146),
        )
        assert "37 of 1,146" in caveat  # thousands separators: a reader, not a database dump
        assert "Clinician Name" in caveat

    async def test_no_entity_column_means_no_coverage_claim(self, org_id):
        """A dataset with no entity column must not get an invented coverage sentence."""
        from app.tools.connectors.tabular import _coverage_clause

        assert _coverage_clause([{"department": "A"}], None, None) == ""
        assert _coverage_clause([{"department": "A"}], "department", None) == ""
