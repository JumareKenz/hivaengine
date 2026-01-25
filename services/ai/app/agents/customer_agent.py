"""
Customer/Beneficiary Agent for state-specific chatbots.

Handles:
- Benefits and eligibility questions
- Enrollment procedures
- Claims status
- State-specific information

Uses state_configs for customization when available.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from app.agents.base import BaseAgent
from app.agents.schemas import AgentResponse, ConfidenceLevel, RetrievedChunk
from app.services.conversation_manager import conversation_manager
from app.services.ollama_client import get_ollama_client
from app.state_kb.service import state_kb_service

logger = logging.getLogger(__name__)


class CustomerAgent(BaseAgent):
    """
    State-specific customer support agent.

    Provides information about:
    - Enrollment procedures
    - Benefits and coverage
    - Policy information
    - State-specific operational procedures

    Uses state config from state_configs/{kb_id}.json if available.
    """

    def __init__(self, kb_id: str, kb_name: str):
        super().__init__(kb_id=kb_id, kb_name=kb_name)

        # Load state config if available
        self._config = None
        try:
            from app.state_configs import load_state_config
            self._config = load_state_config(kb_id)
        except Exception as e:
            logger.debug(f"No state config for {kb_id}: {e}")

        # Apply config thresholds or use defaults
        if self._config:
            self.MIN_EVIDENCE_SCORE = self._config.min_evidence_score
            self.MIN_EVIDENCE_COUNT = self._config.min_evidence_count
        else:
            self.MIN_EVIDENCE_SCORE = 0.3
            self.MIN_EVIDENCE_COUNT = 1

    async def retrieve(self, query: str, top_k: int = 5) -> list[RetrievedChunk]:
        """Retrieve from state knowledge base."""
        context = await state_kb_service.retrieve_async(
            kb_id=self.kb_id,
            query=query,
            k=max(top_k, 5),
            use_cache=True,
        )

        if not context:
            return []

        # Parse context into chunks
        chunks = self._parse_context(context, query)
        return chunks

    def _parse_context(self, context: str, query: str) -> list[RetrievedChunk]:
        """Parse raw context into scored chunks."""
        if not context:
            return []

        # Split by double newlines
        sections = re.split(r'\n\n+', context)
        chunks = []

        query_terms = set(query.lower().split())

        for section in sections:
            section = section.strip()
            if len(section) < 30:
                continue

            # Estimate relevance by term overlap
            section_lower = section.lower()
            matching = sum(1 for t in query_terms if t in section_lower)
            relevance = min(matching / max(len(query_terms), 1), 1.0)

            # Boost for key terms
            boost_terms = ["enroll", "benefit", "eligible", "cover", "claim", "register", "apply"]
            if any(t in section_lower for t in boost_terms):
                relevance = min(relevance + 0.15, 1.0)

            chunks.append(RetrievedChunk(
                content=section,
                source=f"{self.kb_name} Knowledge Base",
                relevance_score=relevance,
            ))

        chunks.sort(key=lambda c: c.relevance_score, reverse=True)
        return chunks[:5]

    async def generate(
        self,
        query: str,
        evidence: list[RetrievedChunk],
        session_id: str,
    ) -> str:
        """Generate customer support response."""
        evidence_text = "\n\n".join([
            f"[Info {i+1}]: {chunk.content}"
            for i, chunk in enumerate(evidence)
        ])

        system_prompt = f"""You are HIVA, a helpful customer support assistant for {self.kb_name}.

GUIDELINES:
1. Answer based ONLY on the information provided below.
2. Be friendly, clear, and helpful. You are HIVA.
3. If information is not available, say "I don't know the answer to that. Please contact the responsible person or agency."
4. Do not make up information about benefits, eligibility, or procedures.
5. Use simple, easy-to-understand language.
6. DO NOT include citations, source references, or "[Info 1]" markers in your response.
7. Just provide the information directly and naturally.

AVAILABLE INFORMATION:
---
{evidence_text}
---

Provide a helpful, accurate response. Do not cite sources in your answer."""

        history = conversation_manager.get_messages(session_id=session_id, max_messages=3)

        ollama_client = await get_ollama_client()
        messages = history + [{"role": "user", "content": query}]

        answer = await ollama_client.chat(
            messages=messages,
            context=system_prompt,
            kb_id=self.kb_id,
        )

        # Clean up
        answer = self._clean_response(answer)

        # Store conversation
        conversation_manager.add_message(session_id, "user", query, kb_id=self.kb_id)
        conversation_manager.add_message(session_id, "assistant", answer, kb_id=self.kb_id)

        return answer

    def _clean_response(self, answer: str) -> str:
        """Clean up response formatting."""
        # Remove markdown
        answer = re.sub(r'\*\*([^*]+)\*\*', r'\1', answer)
        answer = re.sub(r'\*([^*]+)\*', r'\1', answer)
        # Remove source references
        answer = re.sub(r'\[Info \d+\]', '', answer)
        answer = re.sub(r'\s+', ' ', answer)
        return answer.strip()

    def create_greeting_response(self, session_id: str) -> AgentResponse:
        """State-specific greeting with HIVA branding."""
        if self._config and self._config.greeting_message:
            # Inject HIVA name into config greeting if not present
            greeting = self._config.greeting_message
            if "HIVA" not in greeting:
                greeting = greeting.replace("Hello!", "Hello! I'm HIVA.", 1)
                if "Hello! I'm HIVA." not in greeting:
                    greeting = "Hello! I'm HIVA. " + greeting
        else:
            greeting = (
                f"Hello! I'm HIVA, and I'm here to help you with {self.kb_name}. I can assist you with:\n\n"
                "- Enrollment procedures and requirements\n"
                "- Benefits and coverage information\n"
                "- Policy guidelines\n"
                "- General questions about the scheme\n\n"
                "How can I assist you today?"
            )

        return AgentResponse(
            answer=greeting,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )

    def create_refusal(
        self,
        query: str,
        session_id: str,
        reason: str = "Information not available",
    ) -> AgentResponse:
        """State-specific refusal."""
        if self._config and self._config.contact_info:
            answer = f"I don't know the answer to that question. Please contact {self._config.contact_info} for assistance."
        else:
            answer = "I don't know the answer to that question. Please contact the responsible person or agency for assistance."

        return AgentResponse(
            answer=answer,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.NONE,
            confidence_score=0.0,
            is_grounded=True,
            is_refusal=True,
            refusal_reason=reason,
            citations=[],
            evidence_count=0,
        )


# Cache for agent instances
_customer_agents: dict[str, CustomerAgent] = {}


def get_customer_agent(kb_id: str, kb_name: str) -> CustomerAgent:
    """Get or create a customer agent for a state."""
    if kb_id not in _customer_agents:
        _customer_agents[kb_id] = CustomerAgent(kb_id=kb_id, kb_name=kb_name)
    return _customer_agents[kb_id]
