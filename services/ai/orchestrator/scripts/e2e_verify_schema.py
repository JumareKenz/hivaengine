"""
End-to-end verification of the Phase 2E schema capability family (data.schema,
data.schema_dhis2, research.schema, data.schema_rest_api) against real infrastructure.

Chain for data.schema: real RS256 JWT -> throwaway orchestrator -> SchemaCapability ->
UniversalSqlConnector.fetch_schema() -> admin_chat's live GET /api/v2/platform/schema ->
a real Postgres connection registered in admin_chat's platform DB (hiva_db.org_db_connections),
itself pointing at the orchestrator's own real Postgres schema (11 real tables) — genuine
structured introspection, not a mock.

Lives in the orchestrator's own scripts/ (not a capabilities/*/scripts/ package) because
SchemaCapability itself lives in-repo (app/fabric/schema_capability.py), per the "in this
repository" registration path — there is no separate distribution to script alongside.

Run:
    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_schema.py \
        --base-url http://127.0.0.1:8790 \
        --org-id schema-e2e-org-1 \
        --admin-chat-api-key hiva-org-... \
        --admin-chat-connection-id ccac7969-ba34-486a-a98d-536e1b1dbea4
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

SCHEMA_CAPABILITIES = ["data.schema", "data.schema_dhis2", "research.schema", "data.schema_rest_api"]


async def ensure_fixtures(org_id: str, api_key: str, admin_chat_connection_id: str) -> None:
    """Registers a real universal_sql connection for a fresh tenant, pointing at admin_chat's own
    platform-DB-registered connection. Idempotent (get_default short-circuits on rerun)."""
    from app.core.crypto import get_connection_crypto
    from app.core.database import async_session
    from app.repositories.connection_repo import ConnectionRepository
    from app.repositories.tenant_repo import TenantRepository

    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(
            org_id, display_name="Phase2E Schema E2E Org"
        )
        connections = ConnectionRepository(session)
        existing = await connections.get_default(tenant.tenant_id, "universal_sql")
        if existing is None:
            await connections.create(
                tenant_id=tenant.tenant_id,
                connector_type="universal_sql",
                display_name="Phase2E schema E2E connection",
                config={"admin_chat_connection_id": admin_chat_connection_id},
                secret_encrypted=get_connection_crypto().encrypt(api_key),
                is_default=True,
            )
        await session.commit()
    print(f"[fixtures] tenant + universal_sql connection ready for org {org_id}")


def mint_token(org_id: str) -> str:
    from datetime import timedelta
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    # See hiva-reporting's e2e_verify.py for why expires_delta is generous here: this host's
    # local timezone (not UTC) makes shared.auth.JWTProvider mint iat/exp offset from true UTC
    # (see the "jwt-provider-timezone-bug" memory) — irrelevant to the orchestrator-only calls
    # this script makes (60s clock-skew leeway absorbs it), kept generous anyway for parity with
    # the other Phase 2 E2E scripts and so this script is safe to reuse against a stricter host.
    return provider.create_access_token(
        user_id="e2e-phase2e-schema",
        roles=["org_admin"],
        organization_id=org_id,
        expires_delta=timedelta(hours=6),
    )


async def verify(base_url: str, token: str) -> int:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}

    async with httpx.AsyncClient(base_url=base_url, timeout=60.0, headers=headers) as client:
        resp = await client.get("/api/v2/capabilities")
        resp.raise_for_status()
        catalogue = resp.json()
        if isinstance(catalogue, dict):
            catalogue = catalogue.get("capabilities", [])
        names = {c["name"] for c in catalogue}
        missing = set(SCHEMA_CAPABILITIES) - names
        print(f"[catalogue] schema family present: {not missing} (missing: {missing or 'none'})")
        if missing:
            failures.append(f"catalogue missing {missing}")

        # data.schema: the one with a real, live upstream call and real data behind it.
        resp = await client.post("/api/v2/capabilities/data.schema/invoke", json={"payload": {}})
        body = resp.json()
        print(f"[invoke:data.schema] HTTP {resp.status_code}, success={body.get('success')}, "
              f"{body.get('execution_ms')}ms")
        if resp.status_code != 200 or not body.get("success"):
            failures.append(f"data.schema invocation failed: {body}")
        else:
            output = body["output"]
            print(f"[schema] {output['entity_count']} table(s), db_type={output['raw'].get('db_type')}")
            table_names = {e["name"] for e in output["entities"]}
            print(f"[schema] tables: {sorted(table_names)}")
            if "audit_events" not in table_names:
                failures.append(
                    "expected a real orchestrator table (audit_events) in the introspected "
                    f"schema, got {sorted(table_names)}"
                )
            audit_entity = next((e for e in output["entities"] if e["name"] == "audit_events"), None)
            if audit_entity is None or not any(f["name"] == "event_id" for f in audit_entity["fields"]):
                failures.append("audit_events entity missing its known event_id column")

        # The other three: honest, live-but-static/best-effort surfaces (dhis2, documents,
        # rest_api). This fixture only registers a universal_sql connection, so documents/
        # rest_api legitimately have nothing to introspect for this tenant — the connector
        # adapter's own established convention (ConnectorCapability.execute, unchanged by
        # Phase 2E) reports that as a 503 CapabilityUnavailable naming "no connection
        # configured", which is the CORRECT typed refusal here, not a bug. dhis2 has no
        # connection-type gate at all (its fetch_schema returns static semantic entities
        # regardless), so it must succeed.
        for name, requires_connection in (
            ("data.schema_dhis2", False),
            ("research.schema", True),
            ("data.schema_rest_api", True),
        ):
            resp = await client.post(f"/api/v2/capabilities/{name}/invoke", json={"payload": {}})
            body = resp.json()
            print(f"[invoke:{name}] HTTP {resp.status_code}, success={body.get('success')}")
            if requires_connection:
                detail = (body.get("detail") or {}) if resp.status_code != 200 else {}
                ok = resp.status_code == 200 or (
                    resp.status_code == 503 and detail.get("code") == "capability_unavailable"
                    and "No " in detail.get("message", "") and "connection configured" in detail.get("message", "")
                )
                if not ok:
                    failures.append(f"{name}: unexpected response {resp.status_code}: {body}")
            elif resp.status_code != 200:
                failures.append(f"{name}: expected 200 (no connection gate), got {resp.status_code}: {body}")

        # Unauthorized role really gets 403 — same convention as every other Phase 2 family.
        viewer_token = _viewer_token(ARGS.org_id)
        resp = await client.post(
            "/api/v2/capabilities/data.schema/invoke",
            json={"payload": {}},
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        print(f"[authz] org_viewer invoking data.schema → HTTP {resp.status_code}")
        # data.schema mirrors data.query's own permission level (empty required_roles == any
        # authenticated tenant member), so org_viewer must succeed here, not be refused.
        if resp.status_code != 200:
            failures.append(f"org_viewer got {resp.status_code}, expected 200 (matches data.query's own gate)")

    return _report(failures)


def _viewer_token(org_id: str) -> str:
    from datetime import timedelta
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(
        user_id="e2e-phase2e-schema-viewer",
        roles=["org_viewer"],
        organization_id=org_id,
        expires_delta=timedelta(hours=6),
    )


def _report(failures: list[str]) -> int:
    print("\n" + "=" * 60)
    if failures:
        print(f"E2E FAILED — {len(failures)} problem(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("E2E PASSED — schema capability family verified against real infrastructure.")
    return 0


async def main() -> int:
    await ensure_fixtures(ARGS.org_id, ARGS.admin_chat_api_key, ARGS.admin_chat_connection_id)
    token = mint_token(ARGS.org_id)
    return await verify(ARGS.base_url, token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--admin-chat-api-key", required=True)
    parser.add_argument("--admin-chat-connection-id", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
