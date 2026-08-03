"""
Real Postgres exercise of `ConnectionCredentialResolver.resolve` — mirrors
`test_compliance_capabilities.py`'s own convention (the actual hiva_orchestrator database, no
mocking of the DB layer), because the point of this file is proving the real
`connection_id`-targeted lookup, tenant-ownership check, and connector-type check, none of which
had any test coverage before the Multi-Connection Querying foundation increment.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

import pytest

from app.core.crypto import get_connection_crypto
from app.core.database import async_session
from app.repositories.connection_repo import ConnectionRepository
from app.repositories.tenant_repo import TenantRepository
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver


@pytest.fixture
async def tenant_id() -> str:
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(
            f"org-{uuid.uuid4()}"
        )
        await session.commit()
        return str(tenant.tenant_id)


async def _create_connection(
    tenant_id: str, *, connector_type: str = "rest_api", is_default: bool = False,
    config: dict | None = None, secret: str | None = None,
) -> str:
    async with async_session() as session:
        secret_encrypted = get_connection_crypto().encrypt(secret) if secret else None
        connection = await ConnectionRepository(session).create(
            uuid.UUID(tenant_id), connector_type, "test connection",
            config=config or {}, secret_encrypted=secret_encrypted, is_default=is_default,
        )
        await session.commit()
        return str(connection.connection_id)


class TestResolveByConnectionId:
    async def test_resolves_the_specific_connection_not_the_default(self, tenant_id):
        default_id = await _create_connection(tenant_id, is_default=True, config={"base_url": "https://default"})
        other_id = await _create_connection(tenant_id, is_default=False, config={"base_url": "https://other"})

        resolver = ConnectionCredentialResolver(connector_type="rest_api")
        resolved = await resolver.resolve(tenant_id, connection_id=other_id)

        assert resolved.config["base_url"] == "https://other"
        assert resolved.config["base_url"] != "https://default"

    async def test_decrypts_the_real_secret(self, tenant_id):
        conn_id = await _create_connection(tenant_id, secret="real-bearer-token-123")
        resolver = ConnectionCredentialResolver(connector_type="rest_api")

        resolved = await resolver.resolve(tenant_id, connection_id=conn_id)

        assert resolved.secret == "real-bearer-token-123"

    async def test_rejects_a_connection_belonging_to_another_tenant(self, tenant_id):
        other_tenant_id = str(uuid.uuid4())
        async with async_session() as session:
            other_tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(
                f"org-{uuid.uuid4()}"
            )
            await session.commit()
        conn_id = await _create_connection(str(other_tenant.tenant_id))

        resolver = ConnectionCredentialResolver(connector_type="rest_api")
        with pytest.raises(RuntimeError, match="No 'rest_api' connection"):
            await resolver.resolve(tenant_id, connection_id=conn_id)

    async def test_rejects_a_connection_of_the_wrong_connector_type(self, tenant_id):
        conn_id = await _create_connection(tenant_id, connector_type="fhir")

        resolver = ConnectionCredentialResolver(connector_type="rest_api")
        with pytest.raises(RuntimeError, match="No 'rest_api' connection"):
            await resolver.resolve(tenant_id, connection_id=conn_id)

    async def test_rejects_an_unknown_connection_id(self, tenant_id):
        resolver = ConnectionCredentialResolver(connector_type="rest_api")
        with pytest.raises(RuntimeError, match="No 'rest_api' connection"):
            await resolver.resolve(tenant_id, connection_id=str(uuid.uuid4()))


class TestResolveWithoutConnectionId:
    """connection_id=None (the default, and every call site before this increment) must behave
    exactly as before — real regression safety, not just "doesn't crash"."""

    async def test_falls_back_to_the_default_connection(self, tenant_id):
        default_id = await _create_connection(tenant_id, is_default=True, config={"base_url": "https://default"})
        await _create_connection(tenant_id, is_default=False, config={"base_url": "https://other"})

        resolver = ConnectionCredentialResolver(connector_type="rest_api")
        resolved = await resolver.resolve(tenant_id)

        assert resolved.config["base_url"] == "https://default"

    async def test_raises_a_clear_error_when_nothing_is_configured(self):
        resolver = ConnectionCredentialResolver(connector_type="rest_api")
        with pytest.raises(RuntimeError, match="No 'rest_api' connection configured"):
            await resolver.resolve(str(uuid.uuid4()))
