import pytest

from shared.fabric.contracts import (
    Capability,
    CapabilityContext,
    CapabilityRequest,
    CapabilityUnavailable,
    InvalidCapabilityInput,
    PermissionDenied,
)
from shared.fabric.registry import CapabilityRegistry

from hiva_knowledge import build_capabilities
from hiva_knowledge.capabilities import KnowledgeAnswerCapability
from hiva_knowledge.upstream import UpstreamUnreachable

from tests.fixtures import FakeSecrets, FakeUpstream, chat_response, status_error

CTX = CapabilityContext(tenant_id="tenant-1", roles=["org_admin"])


def request_for(question: str = "What is the tariff for service 42?") -> CapabilityRequest:
    return CapabilityRequest(payload={"question": question})


async def test_answer_maps_full_response_and_forwards_slug():
    upstream = FakeUpstream(chat_response())
    cap = KnowledgeAnswerCapability(secrets=FakeSecrets(slug="acme-clinic"), upstream=upstream)
    result = await cap.execute(request_for(), CTX)

    assert result.success
    assert result.output["answer"] == "The tariff for service 42 is 1000."
    assert result.output["confidence_level"] == "HIGH"
    assert result.output["is_grounded"] is True
    assert len(result.output["citations"]) == 1
    assert result.output["citations"][0]["filename"] == "tariff_schedule.pdf"
    call = upstream.calls[0]
    assert call["slug"] == "acme-clinic"
    assert call["message"] == "What is the tariff for service 42?"


async def test_conversation_id_forwarded_for_multi_turn():
    upstream = FakeUpstream(chat_response())
    cap = KnowledgeAnswerCapability(secrets=FakeSecrets(), upstream=upstream)
    await cap.execute(
        CapabilityRequest(payload={"question": "and the drug?", "conversation_id": "c-123"}), CTX
    )
    assert upstream.calls[0]["conversation_id"] == "c-123"


async def test_ungrounded_answer_is_passed_through_not_filtered():
    upstream = FakeUpstream(
        chat_response(is_grounded=False, confidence_level="NONE", confidence_score=0.0, citations=[])
    )
    cap = KnowledgeAnswerCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    assert result.success
    assert result.output["is_grounded"] is False
    assert result.output["citations"] == []


async def test_agent_block_passed_through_verbatim_when_present():
    agent = {"mode": "clinical", "phase": "triage", "confidence": 80, "danger_signs": [], "session_id": "s1", "turn_count": 2, "is_clinical": True, "degraded": False}
    upstream = FakeUpstream(chat_response(agent=agent))
    cap = KnowledgeAnswerCapability(secrets=FakeSecrets(), upstream=upstream)
    result = await cap.execute(request_for(), CTX)
    assert result.output["agent"] == agent


async def test_missing_documents_connection_is_permission_denied():
    cap = KnowledgeAnswerCapability(
        secrets=FakeSecrets(slug=None), upstream=FakeUpstream(chat_response())
    )
    with pytest.raises(PermissionDenied, match="connector_type='documents'"):
        await cap.execute(request_for(), CTX)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(404, InvalidCapabilityInput), (400, InvalidCapabilityInput), (429, CapabilityUnavailable), (500, CapabilityUnavailable)],
)
async def test_upstream_status_translation(status, expected):
    cap = KnowledgeAnswerCapability(
        secrets=FakeSecrets(), upstream=FakeUpstream(error=status_error(status))
    )
    with pytest.raises(expected):
        await cap.execute(request_for(), CTX)


async def test_unreachable_upstream_is_capability_unavailable():
    cap = KnowledgeAnswerCapability(
        secrets=FakeSecrets(), upstream=FakeUpstream(error=UpstreamUnreachable("refused"))
    )
    with pytest.raises(CapabilityUnavailable, match="could not be reached"):
        await cap.execute(request_for(), CTX)


async def test_invalid_payload_rejected_before_any_upstream_call():
    upstream = FakeUpstream(chat_response())
    cap = KnowledgeAnswerCapability(secrets=FakeSecrets(), upstream=upstream)
    with pytest.raises(Exception):
        await cap.execute(CapabilityRequest(payload={"question": ""}), CTX)
    assert upstream.calls == []


def test_contract_registers_and_satisfies_protocol():
    registry = CapabilityRegistry()
    for capability in build_capabilities(FakeSecrets(), chatbot_platform_base_url="http://127.0.0.1:8400"):
        assert isinstance(capability, Capability)
        registry.register(capability)
    assert registry.names() == ["knowledge.answer"]
    d = registry.describe("knowledge.answer", None)
    assert d.permissions.mutating is False
    assert d.permissions.timeout_seconds is not None
    assert d.dependencies == []
    dumped = d.model_dump(mode="json")
    assert "question" in dumped["input_schema"]["properties"]
    assert "citations" in dumped["output_schema"]["properties"]
