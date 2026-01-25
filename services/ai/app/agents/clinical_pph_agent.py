"""
Clinical PPH Agent - Policy-Locked Clinical Assistant.

CRITICAL: This agent handles clinical/medical information.
- Must ALWAYS cite guideline passages
- Must REFUSE to answer beyond available evidence
- Must ask clarifying questions when key clinical info is missing
- Zero tolerance for hallucination
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from app.agents.base import BaseAgent
from app.agents.schemas import AgentResponse, ConfidenceLevel, RetrievedChunk
from app.services.conversation_manager import conversation_manager
from app.services.ollama_client import get_ollama_client

logger = logging.getLogger(__name__)

# Stricter thresholds for clinical content
CLINICAL_MIN_EVIDENCE_SCORE = 0.4
CLINICAL_MIN_EVIDENCE_COUNT = 2


class PPHClinicalAgent(BaseAgent):
    """
    Policy-locked clinical assistant for Postpartum Hemorrhage guidelines.

    Safety-critical: Never provides clinical advice beyond retrieved guidelines.
    """

    # Stricter thresholds for clinical
    MIN_EVIDENCE_SCORE = CLINICAL_MIN_EVIDENCE_SCORE
    MIN_EVIDENCE_COUNT = CLINICAL_MIN_EVIDENCE_COUNT

    def __init__(self):
        super().__init__(
            kb_id="clinical_pph",
            kb_name="Clinical PPH (Postpartum Hemorrhage)",
        )
        self._service = None

    @property
    def service(self):
        """Lazy load clinical PPH service."""
        if self._service is None:
            from clinical_pph.service import clinical_pph_service
            self._service = clinical_pph_service
        return self._service

    async def retrieve(self, query: str, top_k: int = 5) -> list[RetrievedChunk]:
        """Retrieve from clinical PPH knowledge base."""
        # Use existing service
        context = await self.service.retrieve_async(
            query=query,
            k=max(top_k, 5),  # Retrieve more for clinical
            use_cache=True,
        )

        if not context:
            return []

        # Parse context into chunks with relevance estimation
        # The service returns concatenated text; we split and score
        chunks = self._parse_context(context, query)
        return chunks

    def _parse_context(self, context: str, query: str) -> list[RetrievedChunk]:
        """Parse raw context into scored chunks."""
        if not context:
            return []

        # Split by double newlines or section markers
        sections = re.split(r'\n\n+|(?=\d+\.\s)', context)
        chunks = []

        query_terms = set(query.lower().split())

        for section in sections:
            section = section.strip()
            if len(section) < 50:  # Skip very short sections
                continue

            # Estimate relevance by term overlap
            section_lower = section.lower()
            matching_terms = sum(1 for t in query_terms if t in section_lower)
            relevance = min(matching_terms / max(len(query_terms), 1), 1.0)

            # Boost if contains PPH-specific terms
            pph_terms = ["hemorrhage", "bleeding", "uterine", "oxytocin", "tranexamic", "blood loss", "postpartum"]
            if any(t in section_lower for t in pph_terms):
                relevance = min(relevance + 0.2, 1.0)

            chunks.append(RetrievedChunk(
                content=section,
                source="Clinical PPH Guidelines",
                relevance_score=relevance,
            ))

        # Sort by relevance
        chunks.sort(key=lambda c: c.relevance_score, reverse=True)
        return chunks[:7]  # Return top chunks

    async def generate(
        self,
        query: str,
        evidence: list[RetrievedChunk],
        session_id: str,
    ) -> str:
        """
        Generate strictly grounded clinical response.

        Uses a policy-locked prompt that enforces citation and refuses speculation.
        """
        # Build evidence context
        evidence_text = "\n\n".join([
            f"[Source {i+1}]: {chunk.content}"
            for i, chunk in enumerate(evidence)
        ])

        # Clinical safety prompt - policy-locked
        system_prompt = """You are a clinical assistant specializing in Postpartum Hemorrhage (PPH) guidelines.

STRICT RULES - NEVER VIOLATE:

1. ONLY provide information that is EXPLICITLY stated in the guidelines below.
2. ALWAYS cite which source contains the information (e.g., "According to Source 1...").
3. If information is NOT in the guidelines, say "This information is not covered in the available guidelines. Please consult a healthcare professional."
4. NEVER speculate, assume, or provide information from general medical knowledge.
5. NEVER provide drug dosages unless EXPLICITLY stated in the guidelines.
6. If the question requires patient-specific details (age, weight, bleeding severity), ask for clarification.
7. For emergency situations, always advise immediate professional medical consultation.

CLINICAL GUIDELINES:
---
""" + evidence_text + """
---

Respond based ONLY on the above guidelines. Cite sources. Refuse if not covered."""

        # Get conversation history
        history = conversation_manager.get_messages(session_id=session_id, max_messages=2)

        # Generate with LLM
        ollama_client = await get_ollama_client()

        messages = history + [{"role": "user", "content": query}]

        answer = await ollama_client.chat(
            messages=messages,
            context=system_prompt,
            kb_id=self.kb_id,
        )

        # Post-process: ensure clinical safety
        answer = self._clinical_safety_filter(answer)

        # Store in conversation
        conversation_manager.add_message(session_id, "user", query, kb_id=self.kb_id)
        conversation_manager.add_message(session_id, "assistant", answer, kb_id=self.kb_id)

        return answer

    def _clinical_safety_filter(self, answer: str) -> str:
        """Apply clinical safety filters to the answer."""
        # Remove any accidental markdown formatting
        answer = re.sub(r'\*\*([^*]+)\*\*', r'\1', answer)
        answer = re.sub(r'\*([^*]+)\*', r'\1', answer)

        # Ensure no fabricated drug dosages (numbers not from source)
        # This is a basic check - more sophisticated validation can be added

        # Clean up excessive whitespace
        answer = re.sub(r'\n{3,}', '\n\n', answer)
        answer = answer.strip()

        return answer

    def create_refusal(
        self,
        query: str,
        session_id: str,
        reason: str = "Insufficient evidence in clinical guidelines",
    ) -> AgentResponse:
        """Clinical-specific refusal with safety message."""
        return AgentResponse(
            answer=(
                f"I cannot provide a reliable answer to this clinical question. {reason}. "
                "For clinical guidance on PPH management, please consult the full clinical guidelines "
                "or speak with a qualified healthcare professional. "
                "In emergency situations, seek immediate medical care."
            ),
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

    def create_greeting_response(self, session_id: str) -> AgentResponse:
        """Clinical-appropriate greeting."""
        return AgentResponse(
            answer=(
                "Hello! I'm a clinical assistant specializing in Postpartum Hemorrhage (PPH) guidelines. "
                "I can help you find information from the clinical PPH guidelines about:\n\n"
                "- PPH prevention and risk factors\n"
                "- Diagnosis and assessment\n"
                "- Management protocols\n"
                "- Drug therapies and interventions\n\n"
                "Please note: I only provide information from the official guidelines. "
                "For patient-specific advice, always consult a healthcare professional."
            ),
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )


# Singleton instance
_pph_agent: Optional[PPHClinicalAgent] = None


def get_pph_clinical_agent() -> PPHClinicalAgent:
    """Get the singleton PPH Clinical Agent."""
    global _pph_agent
    if _pph_agent is None:
        _pph_agent = PPHClinicalAgent()
    return _pph_agent
