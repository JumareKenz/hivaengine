"""`collaboration.*` — the Multi-Agent Collaboration increment's three capabilities. Each makes its
own LLM call (the first capability family to do so — see app/fabric/collaboration.py's own
docstring), so these tests stub the model router via the same `_FakeRouter` convention
`test_capability_selection.py` already established, rather than paying for a real LLM call."""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import asyncio
import json

import pytest

from app.fabric.registry import build_capability_registry
from shared.fabric.contracts import CapabilityContext, CapabilityDomain, CapabilityRequest, Stability


def _ctx(roles: list[str] | None = None) -> CapabilityContext:
    return CapabilityContext(
        tenant_id="tenant-1", user_id="user-1", roles=roles or ["org_admin"], correlation_id="corr-1"
    )


class _FakeRouter:
    """Verbatim shape of test_capability_selection.py's own `_FakeRouter` — kept local rather than
    imported so this file has no test-to-test coupling."""

    def __init__(self, response: dict) -> None:
        self._response = response

    async def chat_with_usage(self, messages, task, temperature=0.0):
        from shared.llm.client import LLMResponse, LLMUsage

        self.last_messages = messages
        return LLMResponse(
            content=json.dumps(self._response),
            usage=LLMUsage(
                provider="fake", model="fake", prompt_tokens=1, completion_tokens=1, total_tokens=2, latency_ms=1
            ),
        )


class _RaisingRouter:
    async def chat_with_usage(self, *args, **kwargs):
        raise RuntimeError("model unavailable")


def _patch_router(monkeypatch, fake) -> None:
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake)


def test_all_three_are_registered_under_collaborative_intelligence():
    registry = build_capability_registry()
    for name in (
        "collaboration.clinical_specialist_opinion",
        "collaboration.revenue_specialist_opinion",
        "collaboration.synthesize_opinions",
    ):
        descriptor = registry.describe(name)
        assert descriptor.category == "collaboration"
        assert descriptor.domain == CapabilityDomain.COLLABORATIVE_INTELLIGENCE
        assert descriptor.stability == Stability.EXPERIMENTAL
        assert set(descriptor.permissions.required_roles) == {"org_admin", "org_viewer"}
        assert descriptor.permissions.mutating is False
        assert descriptor.permissions.requires_approval is False


class TestClinicalSpecialistOpinion:
    def test_execute_returns_a_real_opinion_tagged_clinical(self, monkeypatch):
        from app.fabric.collaboration import ClinicalSpecialistOpinionCapability

        fake = _FakeRouter(
            {"concern_level": "medium", "summary": "Documentation is ambiguous.", "key_points": ["negated finding"], "confidence": 0.7}
        )
        _patch_router(monkeypatch, fake)
        capability = ClinicalSpecialistOpinionCapability()
        result = asyncio.run(
            capability.execute(
                CapabilityRequest(
                    payload={
                        "clinical_note": "Patient has no chest pain.",
                        "extracted_concepts": [{"text": "chest pain", "negated": True}],
                    }
                ),
                _ctx(),
            )
        )
        assert result.success is True
        assert result.output["opinion"]["specialist"] == "clinical"
        assert result.output["opinion"]["concern_level"] == "medium"

    def test_malformed_llm_output_raises_capability_execution_failed(self, monkeypatch):
        from shared.fabric.contracts import CapabilityExecutionFailed

        from app.fabric.collaboration import ClinicalSpecialistOpinionCapability

        _patch_router(monkeypatch, _RaisingRouter())
        capability = ClinicalSpecialistOpinionCapability()
        with pytest.raises(CapabilityExecutionFailed):
            asyncio.run(
                capability.execute(
                    CapabilityRequest(payload={"clinical_note": "text", "extracted_concepts": []}), _ctx()
                )
            )


class TestRevenueSpecialistOpinion:
    def test_execute_returns_a_real_opinion_tagged_revenue(self, monkeypatch):
        from app.fabric.collaboration import RevenueSpecialistOpinionCapability

        fake = _FakeRouter(
            {"concern_level": "high", "summary": "Recoverable overbilling.", "key_points": ["price variance"], "confidence": 0.9}
        )
        _patch_router(monkeypatch, fake)
        capability = RevenueSpecialistOpinionCapability()
        result = asyncio.run(
            capability.execute(
                CapabilityRequest(
                    payload={
                        "claim_id": "CLM0657298413",
                        "revenue_assessment": {"action": "RECOVER_OVERBILLING", "degraded": False, "rationale": []},
                    }
                ),
                _ctx(),
            )
        )
        assert result.success is True
        assert result.output["opinion"]["specialist"] == "revenue"
        assert result.output["opinion"]["concern_level"] == "high"


class TestSynthesizeOpinions:
    def test_execute_reconciles_both_opinions_into_one_verdict(self, monkeypatch):
        from app.fabric.collaboration import SynthesizeOpinionsCapability

        fake = _FakeRouter(
            {
                "overall_concern_level": "high",
                "combined_summary": "Both specialists flag real risk from different angles.",
                "agreements": ["both flag this encounter as high-risk"],
                "disagreements": ["clinical specialist is less concerned than revenue specialist"],
                "recommendation": "Route to human review before submission.",
            }
        )
        _patch_router(monkeypatch, fake)
        capability = SynthesizeOpinionsCapability()
        result = asyncio.run(
            capability.execute(
                CapabilityRequest(
                    payload={
                        "clinical_opinion": {"specialist": "clinical", "concern_level": "medium", "summary": "x", "key_points": [], "confidence": 0.5},
                        "revenue_opinion": {"specialist": "revenue", "concern_level": "high", "summary": "y", "key_points": [], "confidence": 0.9},
                    }
                ),
                _ctx(),
            )
        )
        assert result.success is True
        synthesis = result.output["synthesis"]
        assert synthesis["overall_concern_level"] == "high"
        assert synthesis["agreements"]
        assert synthesis["disagreements"]
