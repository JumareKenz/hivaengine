"""
Tests for HIVA agent system.

Validates:
1. Responses include citations when evidence is found
2. No evidence → refusal, not hallucination
3. Greetings/thanks handled without retrieval
4. Confidence scores reflect evidence quality
"""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from app.agents.schemas import AgentResponse, Citation, ConfidenceLevel, RetrievedChunk
from app.agents.base import BaseAgent


class TestAgentResponse:
    """Test AgentResponse schema."""

    def test_legacy_dict_only_includes_required_fields(self):
        """Legacy format must only include backward-compatible fields."""
        response = AgentResponse(
            answer="Test answer",
            session_id="sess-123",
            kb_id="test_kb",
            kb_name="Test KB",
            citations=[Citation(text="cite", source="src", relevance_score=0.8)],
            confidence=ConfidenceLevel.HIGH,
            confidence_score=0.9,
            is_grounded=True,
            is_refusal=False,
        )

        legacy = response.to_legacy_dict()

        # Must have these
        assert legacy["answer"] == "Test answer"
        assert legacy["session_id"] == "sess-123"
        assert legacy["kb_id"] == "test_kb"
        assert legacy["kb_name"] == "Test KB"

        # Must NOT have these
        assert "citations" not in legacy
        assert "confidence" not in legacy
        assert "confidence_score" not in legacy

    def test_full_dict_includes_all_fields(self):
        """Full format includes citations and confidence."""
        response = AgentResponse(
            answer="Test",
            session_id="s1",
            kb_id="kb1",
            kb_name="KB1",
            citations=[Citation(text="cite", source="src", relevance_score=0.8)],
            confidence=ConfidenceLevel.HIGH,
            confidence_score=0.9,
            is_grounded=True,
            is_refusal=False,
        )

        full = response.to_full_dict()

        assert "citations" in full
        assert len(full["citations"]) == 1
        assert full["confidence"] == "high"
        assert full["confidence_score"] == 0.9


class TestBaseAgent:
    """Test BaseAgent evidence validation."""

    def test_validate_evidence_no_chunks_returns_none(self):
        """Empty evidence → NONE confidence."""
        agent = self._create_mock_agent()
        is_sufficient, confidence, valid = agent.validate_evidence([])

        assert is_sufficient is False
        assert confidence == ConfidenceLevel.NONE
        assert valid == []

    def test_validate_evidence_low_scores_filtered(self):
        """Chunks below threshold are filtered out."""
        agent = self._create_mock_agent()
        chunks = [
            RetrievedChunk(content="Low score", source="s1", relevance_score=0.1),
            RetrievedChunk(content="Also low", source="s2", relevance_score=0.2),
        ]

        is_sufficient, confidence, valid = agent.validate_evidence(chunks)

        assert is_sufficient is False
        assert confidence == ConfidenceLevel.NONE
        assert len(valid) == 0

    def test_validate_evidence_high_scores_pass(self):
        """High-scoring chunks pass validation."""
        agent = self._create_mock_agent()
        chunks = [
            RetrievedChunk(content="Good match", source="s1", relevance_score=0.8),
            RetrievedChunk(content="Another good", source="s2", relevance_score=0.7),
        ]

        is_sufficient, confidence, valid = agent.validate_evidence(chunks)

        assert is_sufficient is True
        assert confidence == ConfidenceLevel.HIGH
        assert len(valid) == 2

    def test_validate_evidence_medium_confidence(self):
        """Medium-score chunks get MEDIUM confidence."""
        agent = self._create_mock_agent()
        chunks = [
            RetrievedChunk(content="Decent", source="s1", relevance_score=0.5),
            RetrievedChunk(content="OK", source="s2", relevance_score=0.45),
        ]

        is_sufficient, confidence, valid = agent.validate_evidence(chunks)

        assert is_sufficient is True
        assert confidence == ConfidenceLevel.MEDIUM

    def test_classify_query_greeting(self):
        """Greetings are classified correctly."""
        agent = self._create_mock_agent()

        result = agent.classify_query("Hello")
        assert result["is_greeting"] is True
        assert result["needs_retrieval"] is False

        result = agent.classify_query("Hi there!")
        assert result["is_greeting"] is True

    def test_classify_query_thanks(self):
        """Thanks are classified correctly."""
        agent = self._create_mock_agent()

        result = agent.classify_query("Thank you so much!")
        assert result["is_thanks"] is True
        assert result["needs_retrieval"] is False

    def test_classify_query_normal(self):
        """Normal queries need retrieval."""
        agent = self._create_mock_agent()

        result = agent.classify_query("What are the enrollment requirements?")
        assert result["is_greeting"] is False
        assert result["is_thanks"] is False
        assert result["needs_retrieval"] is True

    def test_create_refusal_is_marked_correctly(self):
        """Refusals must have is_refusal=True and confidence=NONE."""
        agent = self._create_mock_agent()

        response = agent.create_refusal("test query", "sess-1", "No evidence")

        assert response.is_refusal is True
        assert response.confidence == ConfidenceLevel.NONE
        assert response.confidence_score == 0.0
        assert response.is_grounded is True  # Refusal is grounded (honest)

    def _create_mock_agent(self) -> BaseAgent:
        """Create a mock agent for testing."""

        class MockAgent(BaseAgent):
            async def retrieve(self, query, top_k=5):
                return []

            async def generate(self, query, evidence, session_id):
                return "Mock answer"

        return MockAgent(kb_id="test", kb_name="Test KB")


class TestClinicalPPHAgent:
    """Test PPH Clinical Agent specific behavior."""

    def test_clinical_has_stricter_thresholds(self):
        """Clinical agent uses stricter evidence thresholds."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent

        agent = PPHClinicalAgent()

        # Clinical should have higher thresholds
        assert agent.MIN_EVIDENCE_SCORE >= 0.4
        assert agent.MIN_EVIDENCE_COUNT >= 2

    def test_clinical_refusal_includes_safety_message(self):
        """Clinical refusals must include healthcare professional advice."""
        from app.agents.clinical_pph_agent import PPHClinicalAgent

        agent = PPHClinicalAgent()
        response = agent.create_refusal("test", "sess", "No evidence")

        # Must include safety language
        assert "healthcare professional" in response.answer.lower() or "medical" in response.answer.lower()
        assert response.is_refusal is True


class TestCustomerAgent:
    """Test Customer/State Agent behavior."""

    def test_customer_agent_greeting_includes_state_name(self):
        """Greeting should mention the specific state."""
        from app.agents.customer_agent import CustomerAgent

        agent = CustomerAgent(kb_id="zamfara", kb_name="Zamfara State")
        response = agent.create_greeting_response("sess-1")

        assert "Zamfara" in response.answer
        assert response.is_refusal is False


class TestZeroHallucinationContract:
    """
    Contract tests: verify zero-hallucination guarantees.

    These tests ensure the agent system enforces:
    1. No answer without evidence
    2. Confidence reflects evidence quality
    3. Refusals are properly marked
    """

    @pytest.mark.asyncio
    async def test_no_evidence_returns_refusal(self):
        """When retrieval returns nothing, agent MUST refuse."""

        class NoEvidenceAgent(BaseAgent):
            async def retrieve(self, query, top_k=5):
                return []  # No evidence

            async def generate(self, query, evidence, session_id):
                return "Should never be called"

        agent = NoEvidenceAgent(kb_id="test", kb_name="Test")
        response = await agent.process("What is X?", "sess-1")

        assert response.is_refusal is True
        assert response.confidence == ConfidenceLevel.NONE
        assert "don't have enough information" in response.answer.lower() or "no relevant information" in response.answer.lower()

    @pytest.mark.asyncio
    async def test_low_evidence_returns_refusal(self):
        """When evidence scores are too low, agent MUST refuse."""

        class LowEvidenceAgent(BaseAgent):
            async def retrieve(self, query, top_k=5):
                return [
                    RetrievedChunk(content="Irrelevant", source="s", relevance_score=0.1)
                ]

            async def generate(self, query, evidence, session_id):
                return "Should never be called"

        agent = LowEvidenceAgent(kb_id="test", kb_name="Test")
        response = await agent.process("What is X?", "sess-1")

        assert response.is_refusal is True
        assert response.confidence == ConfidenceLevel.NONE

    @pytest.mark.asyncio
    async def test_good_evidence_returns_answer_with_citations(self):
        """When evidence is good, response includes citations."""

        class GoodEvidenceAgent(BaseAgent):
            async def retrieve(self, query, top_k=5):
                return [
                    RetrievedChunk(content="Answer is Y", source="doc1", relevance_score=0.8),
                    RetrievedChunk(content="More info", source="doc2", relevance_score=0.7),
                ]

            async def generate(self, query, evidence, session_id):
                return "The answer is Y based on the documentation."

        agent = GoodEvidenceAgent(kb_id="test", kb_name="Test")
        response = await agent.process("What is X?", "sess-1")

        assert response.is_refusal is False
        assert response.confidence in [ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM]
        assert response.citations is not None
        assert len(response.citations) > 0
        assert response.evidence_count >= 2

    @pytest.mark.asyncio
    async def test_greeting_bypasses_retrieval(self):
        """Greetings should NOT trigger retrieval."""

        retrieve_called = False

        class TrackingAgent(BaseAgent):
            async def retrieve(self, query, top_k=5):
                nonlocal retrieve_called
                retrieve_called = True
                return []

            async def generate(self, query, evidence, session_id):
                return "Generated"

        agent = TrackingAgent(kb_id="test", kb_name="Test")
        response = await agent.process("Hello!", "sess-1")

        assert retrieve_called is False
        assert response.is_refusal is False
        assert "hello" in response.answer.lower() or "help" in response.answer.lower()
