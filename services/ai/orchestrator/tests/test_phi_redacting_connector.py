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
from app.core.phi_token_service import reidentify
from app.models.connection import Connection
from app.models.phi_classification import PhiColumnClassification
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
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
        await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant_id))
        await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
        await session.execute(delete(PhiColumnClassification).where(PhiColumnClassification.tenant_id == tenant_id))
        await session.execute(delete(Connection).where(Connection.connection_id == connection_id))
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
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
    async with async_session() as session:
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
