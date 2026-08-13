"""
Real Postgres exercise of PhiRedactingConnector (ADR-011) — proves the wired-together pipeline
actually de-identifies structured data AND scrubs narrative text, not just that its individual
pieces (phi_transforms, phi_token_service, phi_policy) work in isolation. Tenant/connection setup
goes through the real repositories; the inner connector is a fake so no live external SQL/DHIS2/
FHIR server is needed to prove this connector-layer behavior.
"""

import uuid

import pytest
from sqlalchemy import delete

from app.core.database import async_session
from app.core.phi_policy import load_dataset_column_policy, resolve_column_policy
from app.core.phi_token_service import reidentify
from app.core.phi_vault_database import phi_vault_session
from app.models.connection import Connection
from app.models.phi_classification import PhiColumnClassification
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn
from app.models.tenant import Tenant
from app.repositories.connection_repo import ConnectionRepository
from app.repositories.tenant_repo import TenantRepository
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult, SchemaDescriptor
from app.tools.connectors.phi_redacting import PhiRedactingConnector


class FakeHospitalConnector:
    connector_type = "universal_sql"

    def __init__(self, result: ConnectorQueryResult) -> None:
        self._result = result

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        return SchemaDescriptor(connector_type=self.connector_type)

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        return self._result

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        return True


@pytest.fixture
async def tenant_and_connection():
    org_id = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        connection = await ConnectionRepository(session).create(
            tenant_id=tenant.tenant_id,
            connector_type="universal_sql",
            display_name="Test Hospital DB",
            config={},
            secret_encrypted=None,
        )
        await session.commit()
        tenant_id, connection_id = tenant.tenant_id, connection.connection_id

    yield tenant_id, connection_id

    async with async_session() as session:
        await session.execute(delete(PhiColumnClassification).where(PhiColumnClassification.tenant_id == tenant_id))
        await session.execute(delete(Connection).where(Connection.connection_id == connection_id))
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
        await session.commit()

    async with phi_vault_session() as session:
        await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant_id))
        await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
        await session.commit()


async def _confirm(tenant_id, connection_id, column_name, classification, strategy):
    async with async_session() as session:
        session.add(
            PhiColumnClassification(
                tenant_id=tenant_id,
                connection_id=connection_id,
                entity_name="patients",
                column_name=column_name,
                classification=classification,
                transform_strategy=strategy,
                suggested_by="human",
                confirmed=True,
            )
        )
        await session.commit()


async def test_confirmed_direct_identifier_is_pseudonymized_not_raw(tenant_and_connection):
    tenant_id, connection_id = tenant_and_connection
    await _confirm(tenant_id, connection_id, "name", "direct_identifier", "pseudonymize")

    fake = FakeHospitalConnector(
        ConnectorQueryResult(
            success=True,
            answer="The patient Amina Bello was admitted yesterday.",
            data=[{"name": "Amina Bello", "diagnosis_code": "A09"}],
            row_count=1,
        )
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(connection_id))

    result = await wrapped.query("who was admitted", ctx)

    assert result.data[0]["name"] != "Amina Bello"
    assert result.data[0]["name"].startswith("phi_tok_")
    assert result.data[0]["diagnosis_code"] == "A09"  # non-identifying passes through unchanged
    assert "Amina Bello" not in result.answer
    assert result.data[0]["name"] in result.answer  # narrative scrubbed to the SAME token

    # And it's genuinely reversible via the real token vault.
    async with phi_vault_session() as session:
        reidentified = await reidentify(session, tenant_id, result.data[0]["name"])
    assert reidentified == "Amina Bello"


async def test_confirmed_quasi_identifier_dob_is_generalized(tenant_and_connection):
    tenant_id, connection_id = tenant_and_connection
    await _confirm(tenant_id, connection_id, "dob", "quasi_identifier", "generalize_date")

    fake = FakeHospitalConnector(
        ConnectorQueryResult(success=True, data=[{"dob": "1990-03-03"}], row_count=1)
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(connection_id))

    result = await wrapped.query("q", ctx)
    assert result.data[0]["dob"] == "1990"


async def test_unclassified_column_matching_heuristic_is_still_protected(tenant_and_connection):
    """No confirmed classification exists at all — proves the fail-closed name-heuristic fallback
    (ADR-011) actually runs, not just the confirmed-policy path."""
    tenant_id, connection_id = tenant_and_connection

    fake = FakeHospitalConnector(
        ConnectorQueryResult(success=True, data=[{"nin": "12345678901"}], row_count=1)
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(connection_id))

    result = await wrapped.query("q", ctx)
    assert result.data[0]["nin"] != "12345678901"
    assert result.data[0]["nin"].startswith("phi_tok_")


async def test_unclassified_non_matching_column_is_protected_fail_closed(tenant_and_connection):
    """A column that is neither confirmed nor name-heuristic-matched used to pass through
    unprotected (the disclosed gap this test previously documented). ADR-011's fail-closed default
    closes that: an unrecognized column resolves to `unclassified` + `pseudonymize`, not
    `non_identifying` + `passthrough`, so it is protected by default rather than assumed safe."""
    tenant_id, connection_id = tenant_and_connection

    fake = FakeHospitalConnector(
        ConnectorQueryResult(success=True, data=[{"x7": "12345678901"}], row_count=1)
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(connection_id))

    result = await wrapped.query("q", ctx)
    assert result.data[0]["x7"] != "12345678901"
    assert result.data[0]["x7"].startswith("phi_tok_")


async def test_narrative_regex_backstop_catches_pii_not_in_data(tenant_and_connection):
    """Layer 2: an email embedded in the narrative that never appeared as a `data` column value
    is still caught by the regex backstop."""
    tenant_id, connection_id = tenant_and_connection

    fake = FakeHospitalConnector(
        ConnectorQueryResult(
            success=True,
            answer="Contact the patient at amina.bello@example.com for follow-up.",
            data=[{"diagnosis_code": "A09"}],
            row_count=1,
        )
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(connection_id))

    result = await wrapped.query("q", ctx)
    assert "amina.bello@example.com" not in result.answer
    assert "[REDACTED_EMAIL]" in result.answer


async def test_default_connection_resolved_when_ctx_connection_id_is_none(tenant_and_connection):
    """ctx.connection_id=None (the tenant-default path, the common case for a single-connection
    tenant) must still resolve to the real connection and apply its policy — not silently skip
    protection just because no explicit id was supplied this turn."""
    tenant_id, connection_id = tenant_and_connection
    await _confirm(tenant_id, connection_id, "name", "direct_identifier", "pseudonymize")

    fake = FakeHospitalConnector(
        ConnectorQueryResult(success=True, data=[{"name": "Amina Bello"}], row_count=1)
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=None)

    result = await wrapped.query("q", ctx)
    assert result.data[0]["name"] != "Amina Bello"
    assert result.data[0]["name"].startswith("phi_tok_")


async def test_query_with_no_data_or_failure_is_untouched(tenant_and_connection):
    tenant_id, connection_id = tenant_and_connection

    fake = FakeHospitalConnector(ConnectorQueryResult(success=False, error="boom", data=None))
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(connection_id))

    result = await wrapped.query("q", ctx)
    assert result.success is False
    assert result.data is None


class FakeTabularConnector:
    """Stands in for `TabularConnector` — connector_type="tabular" is what routes
    `PhiRedactingConnector.query()` to `load_dataset_column_policy` instead of
    `load_connection_policy`. The real dataset row/column upload machinery isn't needed to prove
    that routing; only a real `StructuredDataset`/`StructuredDatasetColumn` for the policy loader
    itself to read."""

    connector_type = "tabular"

    def __init__(self, result: ConnectorQueryResult) -> None:
        self._result = result

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        return SchemaDescriptor(connector_type=self.connector_type)

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        return self._result

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        return True


@pytest.fixture
async def tenant_and_dataset():
    org_id = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        dataset = StructuredDataset(
            tenant_id=tenant.tenant_id,
            display_name="Cardiology Roster",
            source_filename="cardiology.csv",
            file_hash="deadbeef",
            status="ready",
            row_count=1,
            created_by="test",
        )
        session.add(dataset)
        await session.commit()
        tenant_id, dataset_id = tenant.tenant_id, dataset.dataset_id

    yield tenant_id, dataset_id

    async with async_session() as session:
        await session.execute(delete(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id == dataset_id))
        await session.execute(delete(StructuredDataset).where(StructuredDataset.dataset_id == dataset_id))
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
        await session.commit()

    async with phi_vault_session() as session:
        await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant_id))
        await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
        await session.commit()


async def _classify_column(dataset_id, column_name, classification, strategy):
    async with async_session() as session:
        session.add(
            StructuredDatasetColumn(
                dataset_id=dataset_id,
                column_name=column_name,
                inferred_type="numeric" if strategy == "passthrough" else "string",
                classification=classification,
                transform_strategy=strategy,
            )
        )
        await session.commit()


async def test_dataset_confirmed_passthrough_column_is_not_retokenized(tenant_and_dataset):
    """The bug this fix closes: `documentation_minutes` is stored plain (write-time classification
    already resolved it to non_identifying/passthrough), but the re-check used to always see an
    empty confirmed_policy for a dataset-backed connection_id and fall back to the blind name
    heuristic, which pseudonymized it into a phi_tok_ token on every read."""
    tenant_id, dataset_id = tenant_and_dataset
    await _classify_column(dataset_id, "documentation_minutes", "non_identifying", "passthrough")

    fake = FakeTabularConnector(
        ConnectorQueryResult(
            success=True,
            answer="Average documentation time was 42 minutes.",
            data=[{"documentation_minutes": "42"}],
            row_count=1,
        )
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(dataset_id))

    result = await wrapped.query("average documentation time", ctx)

    assert result.data[0]["documentation_minutes"] == "42"
    assert not result.data[0]["documentation_minutes"].startswith("phi_tok_")
    assert "42" in result.answer
    assert "phi_tok_" not in result.answer


async def test_dataset_confirmed_direct_identifier_is_still_pseudonymized(tenant_and_dataset):
    """The defense-in-depth property this fix must NOT weaken: a dataset-backed column that really
    is a direct identifier is still protected by the re-check, now sourced from the dataset's own
    stored classification instead of the (always-empty, for a dataset) connection-keyed table."""
    tenant_id, dataset_id = tenant_and_dataset
    await _classify_column(dataset_id, "provider_name", "direct_identifier", "pseudonymize")

    fake = FakeTabularConnector(
        ConnectorQueryResult(success=True, data=[{"provider_name": "Dr. Amina Bello"}], row_count=1)
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(dataset_id))

    result = await wrapped.query("q", ctx)
    assert result.data[0]["provider_name"] != "Dr. Amina Bello"
    assert result.data[0]["provider_name"].startswith("phi_tok_")


async def test_dataset_column_with_no_stored_metadata_falls_back_to_heuristic_not_error(tenant_and_dataset):
    """Synthetic invariant-violation case: a `row_data` key with no matching
    `StructuredDatasetColumn` at all (the write-time guarantee this should never happen — see
    `data_uploads.py` — deliberately not relied upon here). `load_dataset_column_policy` must omit
    it rather than error, and `resolve_column_policy` must then fall through to the same fail-closed
    name heuristic every unrecognized column gets — not silently pass the value through raw."""
    tenant_id, dataset_id = tenant_and_dataset
    await _classify_column(dataset_id, "documentation_minutes", "non_identifying", "passthrough")
    # "mystery_field" is deliberately never given a StructuredDatasetColumn row.

    async with async_session() as session:
        confirmed_policy = await load_dataset_column_policy(session, tenant_id, dataset_id)

    assert "documentation_minutes" in confirmed_policy
    assert "mystery_field" not in confirmed_policy

    policy = resolve_column_policy("mystery_field", confirmed_policy)
    assert policy.confirmed is False
    assert policy.classification == "unclassified"
    assert policy.transform_strategy == "pseudonymize"

    # And the live query path actually protects it, rather than passing the orphaned key through.
    fake = FakeTabularConnector(
        ConnectorQueryResult(
            success=True,
            data=[{"documentation_minutes": "42", "mystery_field": "12345678901"}],
            row_count=1,
        )
    )
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(dataset_id))

    result = await wrapped.query("q", ctx)
    assert result.data[0]["documentation_minutes"] == "42"
    assert result.data[0]["mystery_field"] != "12345678901"
    assert result.data[0]["mystery_field"].startswith("phi_tok_")


async def test_dataset_belonging_to_another_tenant_is_not_used(tenant_and_dataset):
    """Tenant isolation for the new loader: a dataset_id that resolves, but to a DIFFERENT tenant
    than ctx.tenant_id, must not leak that other tenant's confirmed policy — falls back to {} (and
    from there to the heuristic), matching load_connection_policy's own tenant-scoped query."""
    _real_tenant_id, dataset_id = tenant_and_dataset
    await _classify_column(dataset_id, "documentation_minutes", "non_identifying", "passthrough")

    other_org_id = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        other_tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(other_org_id)
        await session.commit()
        other_tenant_id = other_tenant.tenant_id

    try:
        async with async_session() as session:
            confirmed_policy = await load_dataset_column_policy(session, other_tenant_id, dataset_id)
        assert confirmed_policy == {}
    finally:
        async with async_session() as session:
            await session.execute(delete(Tenant).where(Tenant.tenant_id == other_tenant_id))
            await session.commit()


async def test_query_result_pseudonymize_batch_called_once_per_column_not_once_per_row(tenant_and_dataset, monkeypatch):
    """The actual bug found live: a chat query against a real ~150k-row dataset took hours, not
    seconds, because PhiRedactingConnector re-checked PHI classification with the OLD per-cell
    pseudonymize() call across the connector's ENTIRE (unbounded) result set — TabularConnector
    returns every row of a dataset in `result.data`, not just what an LLM narration bounds itself
    to (see tabular.py). Spies on the real pseudonymize_batch (letting it run for real) to prove
    the call count is now bounded by column count, not row count: 40 rows across 2 PSEUDONYMIZE
    columns must call pseudonymize_batch exactly twice, never once per cell."""
    import app.tools.connectors.phi_redacting as phi_redacting_module

    tenant_id, dataset_id = tenant_and_dataset
    await _classify_column(dataset_id, "provider_name", "direct_identifier", "pseudonymize")
    await _classify_column(dataset_id, "nin", "direct_identifier", "pseudonymize")

    call_count = 0
    real_batch = phi_redacting_module.pseudonymize_batch

    async def _counting_batch(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return await real_batch(*args, **kwargs)

    monkeypatch.setattr(phi_redacting_module, "pseudonymize_batch", _counting_batch)

    rows = [
        {"provider_name": f"Dr. Provider {i % 5}", "nin": f"{1000 + i % 5}", "diagnosis_code": "A09"}
        for i in range(40)
    ]
    fake = FakeTabularConnector(ConnectorQueryResult(success=True, data=rows, row_count=len(rows)))
    wrapped = PhiRedactingConnector(fake)
    ctx = ConnectorContext(tenant_id=str(tenant_id), connection_id=str(dataset_id))

    result = await wrapped.query("q", ctx)

    assert call_count == 2  # once for "provider_name", once for "nin" — never once per row
    # Correctness held across the batch: dedup — same raw value always resolves to the same token.
    assert result.data[0]["provider_name"] == result.data[5]["provider_name"]
    assert result.data[0]["provider_name"] != result.data[1]["provider_name"]
    assert result.data[0]["provider_name"].startswith("phi_tok_")
    assert result.data[0]["diagnosis_code"] == "A09"  # non-identifying, untouched
