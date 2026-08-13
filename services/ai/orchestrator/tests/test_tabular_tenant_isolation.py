"""
Tenant isolation for uploaded datasets, at the two `TabularConnector` entry points.

Found by probe, 2026-08-11. Every other capability that accepts a `dataset_id`
(`insight.generate_findings`, `data.resolve_provider_names`, `data.correct_upload_classification`,
`data.correct_dataset_vocabulary`) compares `dataset.tenant_id` against the caller's tenant before
returning anything. `TabularConnector` did not — both `fetch_schema` and `query` resolved the
dataset with a bare `session.get(...)`.

The gap was created by this connector's own documented slot reuse: it carries a `dataset_id` in
`ConnectorContext.connection_id`, and `connection_id` is a field the platform treats as a routing
hint (supplied by a frontend, or chosen by the selection LLM), not as proof of ownership. Reusing
the slot silently inherited the trust posture of a field that was never meant to carry authority.

Two distinct disclosures were possible and both are tested, because they leak different things:

  * `query` returned an answer computed over another tenant's rows;
  * `fetch_schema` returned the dataset's display name, source filename, row count — and, after
    value-level profiling was added, its real distinct values and numeric statistics. That path is
    not covered by `PhiRedactingConnector`, which transforms `query` results only, so nothing
    downstream would have masked it.

A registered attacker tenant is used deliberately: an unregistered org id fails earlier on
`resolve_internal_tenant_id` and would make this test pass for the wrong reason.
"""

import uuid

import pytest

from app.core.graph_state import UserContext
from app.fabric.connector_capability import ConnectorCapability
from app.fabric.registry import build_default_connector_registry
from app.fabric.schema_capability import SchemaCapability
from shared.fabric.contracts import CapabilityContext, CapabilityRequest
from tests.test_tabular_connector import _upload_and_wait, org_id  # noqa: F401  (fixture reuse)

pytestmark = pytest.mark.asyncio

_VICTIM_CSV = (
    b"department,secret_revenue\n"
    b"Cardiology,999999\n"
    b"Oncology,888888\n"
)


@pytest.fixture
async def attacker_org():
    yield f"test-org-{uuid.uuid4()}"


def _capabilities():
    connectors = build_default_connector_registry()
    wrapped = connectors.get("tabular")
    return (
        SchemaCapability(wrapped, name="data.schema_uploads", title="s", description="t"),
        ConnectorCapability(wrapped, name="data.query_uploads", title="q", description="t"),
    )


async def _victim_dataset(org_id: str) -> str:
    victim = UserContext(user_id="victim", tenant_id=org_id, roles=["org_admin"])
    return await _upload_and_wait(_VICTIM_CSV, "Victim Data", victim)


async def _register(org: str) -> None:
    """Give the attacker a real upload of its own, so it is a registered tenant of this service."""
    user = UserContext(user_id="attacker", tenant_id=org, roles=["org_admin"])
    await _upload_and_wait(b"department,own\nOwn,1\n", "Attacker Data", user)


class TestCrossTenantAccessIsRefused:
    async def test_schema_discloses_nothing_about_another_tenants_dataset(self, org_id, attacker_org):
        dataset_id = await _victim_dataset(org_id)
        await _register(attacker_org)
        schema_cap, _ = _capabilities()

        result = await schema_cap.execute(
            CapabilityRequest(payload={}),
            CapabilityContext(
                tenant_id=attacker_org, user_id="attacker", roles=["org_admin"],
                connection_id=dataset_id,
            ),
        )

        assert result.output["entities"] == []
        blob = repr(result.output)
        # Names, filenames, column names, and — the regression that matters — real VALUES.
        for leaked in ("Victim", "secret_revenue", "Cardiology", "Oncology", "999999", "888888"):
            assert leaked not in blob, f"cross-tenant schema disclosed {leaked!r}"

    async def test_query_returns_no_answer_over_another_tenants_rows(self, org_id, attacker_org):
        dataset_id = await _victim_dataset(org_id)
        await _register(attacker_org)
        _, query_cap = _capabilities()

        result = await query_cap.execute(
            CapabilityRequest(payload={"question": "What is in this data? List every value."}),
            CapabilityContext(
                tenant_id=attacker_org, user_id="attacker", roles=["org_admin"],
                connection_id=dataset_id,
            ),
        )

        assert result.success is False
        blob = repr(result.output)
        for leaked in ("Cardiology", "Oncology", "999999", "888888"):
            assert leaked not in blob, f"cross-tenant query disclosed {leaked!r}"

    async def test_refusal_does_not_reveal_whether_the_dataset_exists(self, org_id, attacker_org):
        """A caller must not be able to probe which dataset ids exist in other tenants, so a real
        id belonging to someone else and a wholly invented id must be indistinguishable."""
        real_id = await _victim_dataset(org_id)
        await _register(attacker_org)
        _, query_cap = _capabilities()

        async def refusal(dataset_id: str) -> str:
            result = await query_cap.execute(
                CapabilityRequest(payload={"question": "what is here?"}),
                CapabilityContext(
                    tenant_id=attacker_org, user_id="attacker", roles=["org_admin"],
                    connection_id=dataset_id,
                ),
            )
            assert result.success is False
            # A failed CapabilityResult carries no output; the message is a structured ErrorInfo.
            return str(getattr(result.error, "message", result.error) or "").replace(dataset_id, "<id>")

        assert await refusal(real_id) == await refusal(str(uuid.uuid4()))


class TestOwnTenantAccessStillWorks:
    """The fix must refuse strangers without locking out the owner — the failure mode that would
    make this change worse than the leak."""

    async def test_the_owner_still_gets_a_fully_grounded_schema(self, org_id):
        dataset_id = await _victim_dataset(org_id)
        schema_cap, _ = _capabilities()

        result = await schema_cap.execute(
            CapabilityRequest(payload={}),
            CapabilityContext(
                tenant_id=org_id, user_id="victim", roles=["org_admin"], connection_id=dataset_id
            ),
        )

        fields = result.output["entities"][0]["fields"]
        department = next(f for f in fields if f["name"] == "department")
        assert set(department["values"]) == {"Cardiology", "Oncology"}

    async def test_the_owner_still_gets_an_answer(self, org_id):
        dataset_id = await _victim_dataset(org_id)
        _, query_cap = _capabilities()

        result = await query_cap.execute(
            CapabilityRequest(payload={"question": "What departments appear in this data?"}),
            CapabilityContext(
                tenant_id=org_id, user_id="victim", roles=["org_admin"], connection_id=dataset_id
            ),
        )

        assert result.success is True
        assert result.output["answer"]
