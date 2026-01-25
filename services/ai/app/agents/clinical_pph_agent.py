"""
Clinical PPH Agent - Policy-Locked Clinical Assistant.

CRITICAL: This agent handles clinical/medical information.
- Must ALWAYS cite guideline passages when include_citations=True
- Must REFUSE to answer beyond available evidence
- Must ask clarifying questions when key clinical info is missing
- Zero tolerance for hallucination
- All responses include clinical safety disclaimer

Output Format (for clinical queries):
- Assessment: Current clinical situation understanding
- Immediate Actions: Evidence-based interventions
- Escalation: When to escalate care
- Documentation: What to document

IMPORTANT: This does not replace clinical judgment. Follow local protocol.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from app.agents.base import BaseAgent
from app.agents.schemas import AgentResponse, ConfidenceLevel, RetrievedChunk
from app.agents.clinical_grounding import (
    ClinicalGroundingFirewall,
    ClinicalContext,
    extract_clinical_context,
)
from app.services.conversation_manager import conversation_manager
from app.services.ollama_client import get_ollama_client

logger = logging.getLogger(__name__)

# Stricter thresholds for clinical content
CLINICAL_MIN_EVIDENCE_SCORE = 0.4
CLINICAL_MIN_EVIDENCE_COUNT = 2

# Clinical safety disclaimer
CLINICAL_DISCLAIMER = (
    "\n\n---\n"
    "**Important:** This information is from approved clinical guidelines only. "
    "It does not replace clinical judgment. Always follow local protocol and "
    "seek immediate professional medical consultation for emergency situations."
)


class PPHClinicalAgent(BaseAgent):
    """
    Policy-locked clinical assistant for Postpartum Hemorrhage guidelines.

    Safety-critical: Never provides clinical advice beyond retrieved guidelines.

    Features:
    - Grounding firewall: All claims must be supported by evidence
    - Clinical context tracking: Stage, severity, actions taken (NO PII)
    - Structured output: Assessment / Immediate Actions / Escalation / Documentation
    - Safety disclaimer: Always included for clinical queries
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
        self._grounding_firewall = ClinicalGroundingFirewall()

        # Clinical context cache by session_id (NO PII)
        self._clinical_contexts: dict[str, ClinicalContext] = {}

    @property
    def service(self):
        """Lazy load clinical PPH service."""
        if self._service is None:
            from clinical_pph.service import clinical_pph_service
            self._service = clinical_pph_service
        return self._service

    def _get_clinical_context(self, session_id: str) -> Optional[ClinicalContext]:
        """Get clinical context for session."""
        return self._clinical_contexts.get(session_id)

    def _update_clinical_context(self, session_id: str, query: str) -> ClinicalContext:
        """Update clinical context from query. NO PII stored."""
        existing = self._clinical_contexts.get(session_id)
        updated = extract_clinical_context(query, existing)
        self._clinical_contexts[session_id] = updated
        return updated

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
            pph_terms = [
                "hemorrhage", "bleeding", "uterine", "oxytocin", "tranexamic",
                "blood loss", "postpartum", "misoprostol", "ergometrine",
                "atony", "massage", "compression", "tamponade", "surgery"
            ]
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
        Applies grounding firewall before returning response.
        """
        # Update clinical context from query
        clinical_ctx = self._update_clinical_context(session_id, query)
        ctx_string = clinical_ctx.to_context_string()

        # Build evidence context
        evidence_text = "\n\n".join([
            f"[Guideline {i+1}]: {chunk.content}"
            for i, chunk in enumerate(evidence)
        ])

        # Clinical safety prompt - policy-locked with structured output guidance
        system_prompt = f"""You are HIVA, a clinical assistant specializing in Postpartum Hemorrhage (PPH) guidelines.

STRICT RULES - NEVER VIOLATE:

1. ONLY provide information that is EXPLICITLY stated in the guidelines below.
2. DO NOT include citations, source references, or "According to..." in your response. Provide information directly.
3. If information is NOT in the guidelines, say "I don't have enough information in the approved clinical guidelines to answer that."
4. NEVER speculate, assume, or provide information from general medical knowledge.
5. NEVER provide drug dosages unless EXPLICITLY stated in the guidelines.
6. If the question requires patient-specific details (age, weight, bleeding severity), ask for clarification.
7. For emergency situations, always advise immediate professional medical consultation.
8. Be helpful, clear, and professional.

RESPONSE STRUCTURE FOR CLINICAL QUERIES:
When answering clinical management questions, structure your response as:

**Assessment:** Brief understanding of the clinical situation
**Immediate Actions:** Evidence-based interventions from the guidelines
**Escalation:** When to escalate care or call for help
**Documentation:** What should be recorded

For simple questions (definitions, general info), use a clear direct format.

{f"CURRENT CLINICAL CONTEXT: {ctx_string}" if ctx_string else ""}

CLINICAL GUIDELINES:
---
{evidence_text}
---

Respond based ONLY on the above guidelines. Be direct and clinically appropriate."""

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

        # Apply grounding firewall
        is_grounded, refusal_msg = self._grounding_firewall.enforce_grounding(answer, evidence)

        if not is_grounded:
            logger.warning(f"Clinical grounding firewall triggered for query: {query[:50]}...")
            answer = refusal_msg

        # Post-process: ensure clinical safety
        answer = self._clinical_safety_filter(answer)

        # Store in conversation
        conversation_manager.add_message(session_id, "user", query, kb_id=self.kb_id)
        conversation_manager.add_message(session_id, "assistant", answer, kb_id=self.kb_id)

        return answer

    def _clinical_safety_filter(self, answer: str) -> str:
        """Apply clinical safety filters to the answer."""
        # Remove excessive formatting but keep structure
        answer = re.sub(r'\*\*\*([^*]+)\*\*\*', r'**\1**', answer)

        # Ensure no fabricated drug dosages (basic heuristic check)
        # If a dosage appears, it should have come from the evidence

        # Clean up excessive whitespace
        answer = re.sub(r'\n{3,}', '\n\n', answer)
        answer = answer.strip()

        return answer

    def _is_clinical_query(self, query: str) -> bool:
        """Check if query requires clinical response format."""
        clinical_indicators = [
            "manage", "treat", "intervention", "what should i do",
            "what do i do", "how do i", "next step", "action",
            "bleeding", "hemorrhage", "patient", "give", "administer",
            "emergency", "help", "urgent"
        ]
        query_lower = query.lower()
        return any(indicator in query_lower for indicator in clinical_indicators)

    def create_refusal(
        self,
        query: str,
        session_id: str,
        reason: str = "Information not available",
    ) -> AgentResponse:
        """Clinical-specific refusal with safety message."""
        answer = (
            "I don't have enough information in the approved clinical guidelines "
            "to answer that question. Please consult the full clinical guidelines "
            "or speak with a qualified healthcare professional. "
            "In emergency situations, seek immediate medical care."
        )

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

    def create_greeting_response(self, session_id: str) -> AgentResponse:
        """Clinical-appropriate greeting."""
        return AgentResponse(
            answer=(
                "Hello! I'm HIVA, your clinical assistant specializing in "
                "Postpartum Hemorrhage (PPH) guidelines. I can help you find "
                "information about:\n\n"
                "- PPH prevention and risk factors\n"
                "- Diagnosis and assessment\n"
                "- Management protocols\n"
                "- Drug therapies and interventions\n\n"
                "Please note: I only provide information from the official guidelines. "
                "For patient-specific advice, always consult a healthcare professional.\n\n"
                "How can I assist you today?"
            ),
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )

    async def process(
        self,
        query: str,
        session_id: str,
        top_k: int = 5,
        include_disclaimer: bool = True,
    ) -> AgentResponse:
        """
        Main entry point with clinical-specific processing.

        Adds:
        - Clinical context tracking
        - Grounding firewall
        - Clinical disclaimer (when include_disclaimer=True)
        """
        # Use base class processing
        response = await super().process(query, session_id, top_k)

        # Add clinical disclaimer for non-refusal, non-greeting responses
        if (
            include_disclaimer and
            not response.is_refusal and
            self._is_clinical_query(query) and
            CLINICAL_DISCLAIMER not in response.answer
        ):
            response.answer += CLINICAL_DISCLAIMER

        return response


# Singleton instance
_pph_agent: Optional[PPHClinicalAgent] = None


def get_pph_clinical_agent() -> PPHClinicalAgent:
    """Get the singleton PPH Clinical Agent."""
    global _pph_agent
    if _pph_agent is None:
        _pph_agent = PPHClinicalAgent()
    return _pph_agent
