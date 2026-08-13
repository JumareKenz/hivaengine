"""
Real Postgres exercise of data.suggest_phi_classification / data.confirm_phi_classification
(ADR-011). Tenant and connection setup goes through the real repositories, matching every other
capability test's convention in this suite — the fake connector below stands in only for the
external schema-introspection call (fetch_schema), which is the one thing that would otherwise
need a live external SQL/DHIS2/FHIR server to test.
"""

import uuid

import pytest
from sqlalchemy import delete

from app.core.database import async_session
from app.fabric.phi_classification import (
    ConfirmPhiClassificationCapability,
    SuggestPhiClassificationCapability,
)
from app.models.connection import Connection
from app.models.phi_classification import PhiColumnClassification
from app.models.tenant import Tenant
from app.repositories.connection_repo import ConnectionRepository
from app.repositories.tenant_repo import TenantRepository
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult, SchemaDescriptor
from app.tools.registry import ConnectorRegistry
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, InvalidCapabilityInput


class FakeHospitalConnector:
    """A realistic mixed-classification schema: direct identifiers, quasi-identifiers, free text,
    and non-identifying columns all in one entity, so suggestion coverage is provable in one call."""

    connector_type = "universal_sql"

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        return SchemaDescriptor(
            connector_type=self.connector_type,
            entities=[
                {
                    "name": "patients",
                    "description": "Patient records",
                    "fields": [
                        {"name": "patient_id", "type": "text"},
                        {"name": "name", "type": "text"},
                        {"name": "nin", "type": "text"},
                        {"name": "phone", "type": "text"},
                        {"name": "dob", "type": "date"},
                        {"name": "lga", "type": "text"},
                        {"name": "diagnosis_code", "type": "text"},
                        {"name": "clinical_note", "type": "text"},
                        {"name": "admission_cost", "type": "numeric"},
                    ],
                }
            ],
        )

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        raise NotImplementedError("not used by these tests")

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

    yield org_id, connection_id

    async with async_session() as session:
        await session.execute(delete(PhiColumnClassification).where(PhiColumnClassification.tenant_id == tenant_id))
        await session.execute(delete(Connection).where(Connection.connection_id == connection_id))
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
        await session.commit()


def _connectors() -> ConnectorRegistry:
    registry = ConnectorRegistry()
    registry.register(FakeHospitalConnector())
    return registry


async def test_suggest_classifies_mixed_schema_by_column_name(tenant_and_connection):
    org_id, connection_id = tenant_and_connection
    cap = SuggestPhiClassificationCapability(_connectors())
    ctx = CapabilityContext(tenant_id=org_id, user_id="user-1", roles=["org_admin"])

    result = await cap.execute(
        CapabilityRequest(payload={"connection_id": str(connection_id)}), ctx
    )

    assert result.success
    by_column = {s["column_name"]: s for s in result.output["suggestions"]}
    assert by_column["name"]["classification"] == "direct_identifier"
    assert by_column["nin"]["classification"] == "direct_identifier"
    assert by_column["phone"]["classification"] == "direct_identifier"
    assert by_column["dob"]["classification"] == "quasi_identifier"
    assert by_column["lga"]["classification"] == "quasi_identifier"
    assert by_column["clinical_note"]["classification"] == "free_text"
    assert by_column["diagnosis_code"]["classification"] == "non_identifying"
    assert by_column["admission_cost"]["classification"] == "non_identifying"
    assert by_column["patient_id"]["classification"] == "direct_identifier"
    for s in result.output["suggestions"]:
        assert s["confirmed"] is False
        assert s["suggested_by"] == "machine"


async def test_suggest_rejects_another_tenants_connection(tenant_and_connection):
    _, connection_id = tenant_and_connection
    other_org_id = f"other-org-{uuid.uuid4()}"
    async with async_session() as session:
        other_tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(other_org_id)
        await session.commit()
        other_tenant_id = other_tenant.tenant_id

    try:
        cap = SuggestPhiClassificationCapability(_connectors())
        wrong_tenant_ctx = CapabilityContext(tenant_id=other_org_id, user_id="user-1", roles=["org_admin"])

        with pytest.raises(InvalidCapabilityInput):
            await cap.execute(CapabilityRequest(payload={"connection_id": str(connection_id)}), wrong_tenant_ctx)
    finally:
        async with async_session() as session:
            await session.execute(delete(Tenant).where(Tenant.tenant_id == other_tenant_id))
            await session.commit()


async def test_confirm_writes_and_supersedes(tenant_and_connection):
    org_id, connection_id = tenant_and_connection
    cap = ConfirmPhiClassificationCapability()
    ctx = CapabilityContext(tenant_id=org_id, user_id="confirming-admin", roles=["org_admin"])

    result1 = await cap.execute(
        CapabilityRequest(
            payload={
                "connection_id": str(connection_id),
                "classifications": [
                    {
                        "entity_name": "patients",
                        "column_name": "name",
                        "classification": "direct_identifier",
                        "transform_strategy": "pseudonymize",
                    }
                ],
            }
        ),
        ctx,
    )
    assert result1.success
    assert result1.output["confirmed_count"] == 1

    async with async_session() as session:
        from sqlalchemy import select

        rows = (
            await session.execute(
                select(PhiColumnClassification).where(
                    PhiColumnClassification.connection_id == connection_id,
                    PhiColumnClassification.column_name == "name",
                )
            )
        ).scalars().all()
    assert len(rows) == 1
    assert rows[0].superseded_at is None
    assert rows[0].confirmed is True
    assert rows[0].confirmed_by == "confirming-admin"

    # Re-confirm the same column with a different strategy — must supersede, not duplicate.
    result2 = await cap.execute(
        CapabilityRequest(
            payload={
                "connection_id": str(connection_id),
                "classifications": [
                    {
                        "entity_name": "patients",
                        "column_name": "name",
                        "classification": "direct_identifier",
                        "transform_strategy": "redact",
                    }
                ],
            }
        ),
        ctx,
    )
    assert result2.success

    async with async_session() as session:
        from sqlalchemy import select

        rows = (
            await session.execute(
                select(PhiColumnClassification).where(
                    PhiColumnClassification.connection_id == connection_id,
                    PhiColumnClassification.column_name == "name",
                )
            )
        ).scalars().all()
    current = [r for r in rows if r.superseded_at is None]
    superseded = [r for r in rows if r.superseded_at is not None]
    assert len(current) == 1, "exactly one current row must survive a re-confirmation"
    assert len(superseded) == 1
    assert current[0].transform_strategy == "redact"
    assert superseded[0].transform_strategy == "pseudonymize"


async def test_confirm_rejects_unknown_classification_value(tenant_and_connection):
    org_id, connection_id = tenant_and_connection
    cap = ConfirmPhiClassificationCapability()
    ctx = CapabilityContext(tenant_id=org_id, user_id="user-1", roles=["org_admin"])

    with pytest.raises(InvalidCapabilityInput):
        await cap.execute(
            CapabilityRequest(
                payload={
                    "connection_id": str(connection_id),
                    "classifications": [
                        {
                            "entity_name": "patients",
                            "column_name": "name",
                            "classification": "super_secret",
                            "transform_strategy": "pseudonymize",
                        }
                    ],
                }
            ),
            ctx,
        )
