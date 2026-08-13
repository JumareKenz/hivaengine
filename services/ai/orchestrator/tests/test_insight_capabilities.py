"""Thin capability-wrapper tests: registration, descriptor shape, and that the pure/no-upstream
capabilities (data.list_uploads with no tenant, insight.prioritize_findings,
insight.executive_summary with no input) round-trip faithfully. LLM-calling paths
(insight.generate_findings, insight.executive_summary's real synthesis) and data.list_uploads
against real seeded data are covered live by manual E2E against a running instance (same
convention test_workflow_api.py's own docstring documents for workflow execution), not here.

One exception: TestGenerateFindingsSampleDisclosure below. That deterministic disclosure logic
(app/fabric/insight.py's GenerateFindingsCapability.execute(), appended AROUND the real LLM call in
_generate()) is pure/testable on its own — `_generate()` itself is monkeypatched to a canned
result, honoring this file's own "no live LLM calls" scope while still really exercising the new
code path, not the LLM's judgment."""

import asyncio
import io
import uuid

import pytest
from fastapi import UploadFile
from sqlalchemy import delete, select

from app.api.v2 import data_uploads as data_uploads_module
from app.api.v2.data_uploads import upload_tabular_dataset
from app.core.database import async_session
from app.core.graph_state import UserContext
from app.core.phi_vault_database import phi_vault_session
from app.fabric.insight import (
    CorrelateDatasetsCapability,
    ExecutiveSummaryCapability,
    Finding,
    GenerateFindingsCapability,
    ListUploadsCapability,
    PrioritizeFindingsCapability,
)
from app.fabric.registry import build_capability_registry
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, HealthStatus, Stability


def _ctx(roles: list[str] | None = None, tenant_id: str = "tenant-unregistered-1") -> CapabilityContext:
    return CapabilityContext(
        tenant_id=tenant_id, user_id="user-1", roles=roles or ["org_admin"], correlation_id="corr-1"
    )


@pytest.mark.parametrize(
    "name,expected_category",
    [
        ("data.list_uploads", "data"),
        ("insight.generate_findings", "insight"),
        ("insight.prioritize_findings", "insight"),
        ("insight.executive_summary", "insight"),
        ("insight.compare_periods", "insight"),
        ("insight.correlate_datasets", "insight"),
    ],
)
def test_registered_in_the_live_registry(name, expected_category):
    registry = build_capability_registry()
    descriptor = registry.describe(name)
    assert descriptor.category == expected_category
    assert descriptor.stability == Stability.EXPERIMENTAL
    assert set(descriptor.permissions.required_roles) == {"org_admin", "org_viewer"}
    assert descriptor.permissions.mutating is False


@pytest.mark.asyncio
async def test_list_uploads_on_an_unregistered_tenant_returns_empty_not_an_error():
    """A tenant that has never invoked anything (no bridge row in `tenants` yet) has no datasets —
    this must degrade to an empty list, not raise, since 'never uploaded anything' is a completely
    normal state, not an error condition."""
    capability = ListUploadsCapability()
    result = await capability.execute(CapabilityRequest(payload={}), _ctx())
    assert result.success is True
    assert result.output["datasets"] == []


@pytest.mark.asyncio
async def test_prioritize_findings_round_trips_the_pure_function():
    capability = PrioritizeFindingsCapability()
    request = CapabilityRequest(
        payload={
            "dataset_findings": [
                {
                    "item": {"dataset_id": "ds1"},
                    "output": {
                        "dataset_id": "ds1",
                        "display_name": "Test Dataset",
                        "report_type": "finance",
                        "findings": [
                            {
                                "narrative": "Revenue declining",
                                "impact_score": "critical",
                                "confidence": 0.9,
                                "business_impact": "major",
                                "clinical_impact": "",
                            }
                        ],
                    },
                    "error": None,
                    "approval_required": False,
                }
            ]
        }
    )
    result = await capability.execute(request, _ctx())
    assert result.success is True
    assert result.correlation_id == "corr-1"
    assert result.output["count"] == 1
    assert result.output["ranked_findings"][0]["dataset_id"] == "ds1"
    assert result.output["ranked_findings"][0]["impact_score"] == "critical"


@pytest.mark.asyncio
async def test_executive_summary_with_no_findings_degrades_gracefully_no_llm_call():
    capability = ExecutiveSummaryCapability()
    result = await capability.execute(CapabilityRequest(payload={"ranked_findings": []}), _ctx())
    assert result.success is True
    assert "No findings" in result.output["overview"]


@pytest.mark.asyncio
async def test_correlate_datasets_with_fewer_than_two_usable_datasets_degrades_gracefully_no_llm_call():
    """Real E2E covers a genuine correlation across usable datasets — this covers the fail-safe
    branch (e.g. all-but-one dataset failed to generate findings) without needing an LLM."""
    capability = CorrelateDatasetsCapability()
    request = CapabilityRequest(
        payload={
            "dataset_findings": [
                {"item": {"dataset_id": "ds1"}, "output": {"findings": []}, "error": None},
                {"item": {"dataset_id": "ds2"}, "output": None, "error": "LLM timeout"},
            ]
        }
    )
    result = await capability.execute(request, _ctx())
    assert result.success is True
    assert result.output["correlation"] == ""
    assert "ds2" in result.output["caveat"]


@pytest.mark.asyncio
async def test_health_is_always_healthy_for_no_upstream_capabilities():
    for capability in (ListUploadsCapability(), PrioritizeFindingsCapability()):
        health = await capability.health()
        assert health.status == HealthStatus.HEALTHY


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


class TestGenerateFindingsSampleDisclosure:
    """Real bug found live (M&E field-test simulation, 2026-08-09): an executive briefing over a
    long-format dataset reported a headline number ("129.6 hours per day") that exists nowhere in
    the underlying rows — no sample-size disclosure existed anywhere in this capability's output to
    even hint the findings were built from a small slice, let alone guard against fabricated
    cross-row arithmetic. This class proves the deterministic (non-LLM) half of that fix: a real
    disclosure Finding is appended exactly when the dataset's true row count exceeds what the LLM
    was shown, and never when it doesn't."""

    async def test_disclosure_finding_appended_when_dataset_exceeds_the_sample(self, org_id, monkeypatch):
        from app.fabric import insight as insight_module

        async def _fake_generate(self, display_name, report_type, rows, **_kwargs):
            return [Finding(narrative="A real LLM finding.", impact_score="high", confidence=0.9)]

        monkeypatch.setattr(GenerateFindingsCapability, "_generate", _fake_generate)

        # _FINDINGS_SAMPLE_SIZE rows shown to the LLM is 50 — 60 rows guarantees the dataset's real
        # row_count (60) exceeds that, exercising the disclosure path genuinely, not hypothetically.
        assert insight_module._FINDINGS_SAMPLE_SIZE == 50
        rows = "".join(f"{i}\n" for i in range(60))
        csv_bytes = ("value\n" + rows).encode()
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        dataset_id = await _upload_and_wait(csv_bytes, "Large Metrics", admin)

        capability = GenerateFindingsCapability()
        result = await capability.execute(
            CapabilityRequest(payload={"dataset_id": dataset_id}), _ctx(tenant_id=org_id)
        )

        assert result.success is True
        findings = result.output["findings"]
        assert len(findings) == 2  # the real LLM finding, plus the deterministic disclosure
        assert findings[0]["narrative"] == "A real LLM finding."
        disclosure = findings[1]
        assert "50 of 60 total rows" in disclosure["narrative"]
        assert disclosure["business_impact"] == "data completeness"

    async def test_no_disclosure_when_the_whole_dataset_fits_in_the_sample(self, org_id, monkeypatch):
        async def _fake_generate(self, display_name, report_type, rows, **_kwargs):
            return [Finding(narrative="A real LLM finding.", impact_score="high", confidence=0.9)]

        monkeypatch.setattr(GenerateFindingsCapability, "_generate", _fake_generate)

        csv_bytes = b"value\n1\n2\n3\n"  # 3 rows, nowhere near the 50-row sample bound
        admin = UserContext(user_id="admin-1", tenant_id=org_id, roles=["org_admin"])
        dataset_id = await _upload_and_wait(csv_bytes, "Small Metrics", admin)

        capability = GenerateFindingsCapability()
        result = await capability.execute(
            CapabilityRequest(payload={"dataset_id": dataset_id}), _ctx(tenant_id=org_id)
        )

        assert result.success is True
        findings = result.output["findings"]
        assert len(findings) == 1  # no synthetic disclosure appended — nothing was truncated
        assert findings[0]["narrative"] == "A real LLM finding."
