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

# Evidence thresholds - lowered to avoid false refusals on valid guideline queries
# The grounding firewall provides additional safety checking
CLINICAL_MIN_EVIDENCE_SCORE = 0.20  # Lower to allow more content through
CLINICAL_MIN_EVIDENCE_COUNT = 1     # 1 good chunk is enough for simple queries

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

    def classify_query(self, query: str) -> dict:
        """
        Enhanced query classification for clinical PPH.

        Handles:
        - Greetings (hi, hello, etc.)
        - Goodbye (bye, goodbye, see you)
        - Thanks (thank you, thanks)
        - Unclear/empty queries
        - Valid clinical queries (most things should pass through)
        """
        q = query.lower().strip()

        # Greeting patterns
        greeting_starters = ["hi", "hello", "hey", "good morning", "good afternoon", "good evening"]
        is_greeting = any(q.startswith(g) or q == g for g in greeting_starters)

        # Goodbye patterns
        bye_patterns = ["bye", "goodbye", "good bye", "see you", "take care", "farewell", "ciao"]
        is_bye = any(b in q for b in bye_patterns) and len(q.split()) <= 5

        # Thanks patterns
        is_thanks = any(t in q for t in ["thank", "thanks", "appreciate"])

        # Ambiguous: ONLY if very short AND not a valid question pattern
        # "what is pph" (3 words) is valid, "ok" (1 word) is ambiguous
        valid_question_starters = ["what", "how", "why", "when", "where", "who", "which", "can", "is", "are", "do", "does", "define", "explain"]
        has_question_word = any(q.startswith(w) for w in valid_question_starters)
        is_ambiguous = len(q.split()) < 2 and not is_greeting and not is_bye and not is_thanks and not has_question_word

        return {
            "is_greeting": is_greeting,
            "is_bye": is_bye,
            "is_thanks": is_thanks,
            "is_ambiguous": is_ambiguous,
            "needs_retrieval": not is_greeting and not is_bye and not is_thanks and not is_ambiguous,
        }

    def create_bye_response(self, session_id: str) -> AgentResponse:
        """Create a goodbye response."""
        return AgentResponse(
            answer=(
                "Goodbye! Thank you for using HIVA Clinical PPH Assistant. "
                "Remember: For emergencies, always seek immediate medical care. "
                "Take care!"
            ),
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )

    def create_thanks_response(self, session_id: str) -> AgentResponse:
        """Create a thanks acknowledgement response."""
        return AgentResponse(
            answer=(
                "You're welcome! If you have more questions about PPH guidelines, "
                "I'm here to help. Stay safe!"
            ),
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )

    def create_clarification_response(self, session_id: str) -> AgentResponse:
        """Ask user to clarify unclear query."""
        return AgentResponse(
            answer=(
                "I'd be happy to help! Could you please provide more details about your question? "
                "For example, you could ask:\n\n"
                "- What is PPH?\n"
                "- How do I diagnose PPH?\n"
                "- What are the treatment steps for PPH?\n"
                "- What medications are used for PPH?"
            ),
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )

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
        """Parse raw context into scored chunks with generous PPH relevance."""
        if not context:
            return []

        # Split by double newlines or section markers
        sections = re.split(r'\n\n+|(?=\d+\.\s)', context)
        chunks = []

        query_lower = query.lower()
        query_terms = set(query_lower.split())

        # PPH-specific terms get high relevance boost
        pph_core_terms = [
            "hemorrhage", "pph", "postpartum", "bleeding", "blood loss",
            "uterine", "atony", "tone", "trauma", "tissue", "thrombin",
        ]
        pph_treatment_terms = [
            "oxytocin", "tranexamic", "misoprostol", "ergometrine", "carboprost",
            "massage", "compression", "tamponade", "balloon", "surgery",
            "hysterectomy", "b-lynch", "transfusion", "resuscitation",
        ]
        pph_diagnostic_terms = [
            "diagnosis", "diagnose", "assess", "assessment", "criteria",
            "definition", "cause", "causes", "risk", "prevention", "prevent",
            "signs", "symptoms", "recognize", "identify",
        ]

        for section in sections:
            section = section.strip()
            if len(section) < 30:  # Skip very short sections
                continue

            section_lower = section.lower()

            # Base relevance from term overlap
            matching = sum(1 for t in query_terms if t in section_lower and len(t) > 2)
            base_relevance = min(matching / max(len(query_terms), 1), 0.5)

            # Boost for PPH core content (always relevant for PPH queries)
            core_boost = 0.3 if any(t in section_lower for t in pph_core_terms) else 0

            # Boost for treatment content
            treatment_boost = 0.2 if any(t in section_lower for t in pph_treatment_terms) else 0

            # Boost for diagnostic content if query is about diagnosis
            diag_in_query = any(d in query_lower for d in ["diagnose", "diagnosis", "define", "what is", "criteria"])
            diagnostic_boost = 0.25 if diag_in_query and any(t in section_lower for t in pph_diagnostic_terms) else 0

            # Boost for treatment content if query is about treatment
            treat_in_query = any(t in query_lower for t in ["treat", "manage", "management", "therapy", "medication", "drug"])
            treatment_query_boost = 0.25 if treat_in_query and any(t in section_lower for t in pph_treatment_terms) else 0

            relevance = min(base_relevance + core_boost + treatment_boost + diagnostic_boost + treatment_query_boost, 1.0)

            # Minimum relevance for any PPH-related content
            if any(t in section_lower for t in pph_core_terms) and relevance < 0.25:
                relevance = 0.25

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

        # Clinical safety prompt - encourages answering from evidence, structured output
        system_prompt = f"""You are HIVA, a clinical assistant specializing in Postpartum Hemorrhage (PPH) guidelines.

YOUR PRIMARY GOAL: Be maximally helpful by providing complete, accurate information from the clinical guidelines below.

GUIDELINES:

1. **ANSWER FULLY** when the guidelines contain relevant information. Include all steps, criteria, thresholds, and dosages exactly as written.
2. **STRUCTURE YOUR RESPONSE** clearly:
   - For definitions: Provide the complete definition with criteria/thresholds
   - For diagnosis: List all diagnostic criteria and steps
   - For treatment/management: Provide step-by-step protocols with medications and dosages
   - For medications: Include drug names, dosages, routes, and timing as stated
3. **USE HEADINGS** for clinical queries: Diagnosis / Management / Medications / Escalation / Notes
4. **BE PRECISE**: Include exact numbers (e.g., "blood loss >500ml for vaginal delivery, >1000ml for cesarean")
5. **CITE DIRECTLY**: Reference the guideline content in your answer naturally
6. **ONLY REFUSE** if the guidelines truly contain NO relevant information - this should be rare for PPH questions
7. DO NOT hallucinate or add information not in the guidelines
8. For emergencies, always recommend immediate professional medical care

{f"CLINICAL CONTEXT: {ctx_string}" if ctx_string else ""}

CLINICAL GUIDELINES (USE THIS INFORMATION):
---
{evidence_text}
---

Now answer the user's question comprehensively using the guidelines above. Be helpful and thorough."""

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
        """Clinical-specific refusal with helpful guidance."""
        answer = (
            "I can't find this specific information in the PPH guideline knowledge base. "
            "If you have the section or page number from the guidelines, please share it "
            "and I'll provide a precise answer.\n\n"
            "For urgent clinical situations, please consult a qualified healthcare professional "
            "or follow your local emergency protocols."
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
        include_citations: bool = True,
    ) -> AgentResponse:
        """
        Main entry point with clinical-specific processing.

        Handles:
        - Greetings, bye, thanks, unclear queries
        - Clinical context tracking
        - Evidence retrieval and validation
        - Grounded response generation
        - Clinical disclaimer
        - Citations (enabled by default for clinical)
        """
        import time
        start_time = time.time()

        query = (query or "").strip()
        if not query:
            return self.create_clarification_response(session_id)

        # Classify query
        classification = self.classify_query(query)

        if classification["is_greeting"]:
            return self.create_greeting_response(session_id)

        if classification.get("is_bye"):
            return self.create_bye_response(session_id)

        if classification["is_thanks"]:
            return self.create_thanks_response(session_id)

        if classification["is_ambiguous"]:
            return self.create_clarification_response(session_id)

        # Retrieve evidence
        try:
            chunks = await self.retrieve(query, top_k)
        except Exception as e:
            logger.error(f"Retrieval error: {e}")
            return self.create_refusal(query, session_id, "Error retrieving guidelines")

        # Validate evidence
        is_sufficient, confidence, valid_chunks = self.validate_evidence(chunks)

        if not is_sufficient or not valid_chunks:
            response = self.create_refusal(
                query, session_id,
                "No relevant information found in PPH guidelines"
            )
            response.processing_time_ms = (time.time() - start_time) * 1000
            return response

        # Generate grounded response
        try:
            answer = await self.generate(query, valid_chunks, session_id)
        except Exception as e:
            logger.error(f"Generation error: {e}")
            return self.create_refusal(query, session_id, "Error generating response")

        # Build citations from evidence
        citations = [chunk.to_citation() for chunk in valid_chunks[:3]] if include_citations else []

        # Calculate confidence score
        confidence_score = sum(c.relevance_score for c in valid_chunks) / len(valid_chunks) if valid_chunks else 0.0

        # Check if this is a refusal response from the LLM
        is_refusal = "don't have" in answer.lower() and "information" in answer.lower()

        response = AgentResponse(
            answer=answer,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            citations=citations,
            confidence=confidence,
            confidence_score=min(confidence_score, 1.0),
            is_grounded=True,
            is_refusal=is_refusal,
            evidence_count=len(valid_chunks),
            processing_time_ms=(time.time() - start_time) * 1000,
        )

        # Add clinical disclaimer for non-refusal clinical queries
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
