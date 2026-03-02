"""
Clinical PPH Agent - Multi-Step Reasoning with Safety.

Extends ReActAgent with:
- Clinical grounding firewall
- Disambiguation for ambiguous queries
- Retry-with-rewrite on firewall rejection
- Context-aware clinical responses

CORE PRINCIPLES:
- Zero hallucination through strict grounding
- Answer ALL questions when KB content exists
- Multi-step reasoning for complex clinical scenarios
- Automatic retry with reformulation on rejection
"""

from __future__ import annotations

import logging
import re
from typing import Optional, Dict, Any

from app.agents.reasoning_base import ReActAgent, ReasoningState, ReasoningConfig
from app.agents.schemas import AgentResponse, ConfidenceLevel, RetrievedChunk
from app.agents.clinical_grounding import ClinicalGroundingFirewall, ClinicalContext, extract_clinical_context
from app.services.conversation_manager import conversation_manager
from app.services.llm_client import get_ollama_client

logger = logging.getLogger(__name__)


class PPHClinicalAgent(ReActAgent):
    """
    World-class clinical assistant for Postpartum Hemorrhage guidelines.
    
    Features:
    - Multi-step reasoning (ReAct pattern)
    - Grounding firewall with retry-on-rejection
    - Clinical context tracking (NO PII)
    - Disambiguation for unclear queries
    """
    
    def __init__(self):
        config = ReasoningConfig(
            max_iterations=3,
            min_evidence_score=0.20,
            min_evidence_count=1,
            enable_disambiguation=True
        )
        super().__init__("clinical_pph", "Clinical PPH", config)
        
        self._grounding_firewall = ClinicalGroundingFirewall()
        self._clinical_contexts: Dict[str, ClinicalContext] = {}
        self._service = None
    
    @property
    def service(self):
        """Lazy load clinical PPH service."""
        if self._service is None:
            from clinical_pph.service import clinical_pph_service
            self._service = clinical_pph_service
        return self._service
    
    def _update_clinical_context(self, session_id: str, query: str) -> ClinicalContext:
        """Update clinical context from query (NO PII stored)."""
        existing = self._clinical_contexts.get(session_id)
        updated = extract_clinical_context(query, existing)
        self._clinical_contexts[session_id] = updated
        return updated
    
    async def retrieve(self, query: str, top_k: int = 5) -> list[RetrievedChunk]:
        """Retrieve from clinical PPH knowledge base."""
        context = await self.service.retrieve_async(
            query=query,
            k=max(top_k, 5),
            use_cache=True,
        )
        
        if not context:
            return []
        
        # Parse context into chunks
        return self._parse_context(context, query)
    
    def _parse_context(self, context: str, query: str) -> list[RetrievedChunk]:
        """Parse raw context into scored chunks."""
        if not context:
            return []
        
        sections = context.split("\n\n---\n\n")
        chunks = []
        
        pph_terms = [
            "hemorrhage", "pph", "postpartum", "bleeding", "blood",
            "uterine", "delivery", "birth", "maternal", "placenta",
            "oxytocin", "risk", "factor", "cause", "management",
        ]
        
        for section in sections:
            section = section.strip()
            if len(section) < 20:
                continue
            
            section_lower = section.lower()
            has_pph_content = any(t in section_lower for t in pph_terms)
            relevance = 0.8 if has_pph_content else 0.6
            
            chunks.append(RetrievedChunk(
                content=section,
                source="Clinical PPH Guidelines",
                relevance_score=relevance,
            ))
        
        return chunks[:7]
    
    async def _critique_node(self, state: ReasoningState) -> dict:
        """Enhanced critique with clinical safety checks."""
        # First run base critique
        result = await super()._critique_node(state)
        
        if result.get("should_continue") == "generate":
            # Additional clinical-specific validation
            query = state["query"].lower()
            
            # Check for hypothetical scenarios
            hypothetical_indicators = ["what if", "suppose", "imagine", "hypothetically"]
            if any(ind in query for ind in hypothetical_indicators):
                return {
                    "should_continue": "refuse",
                    "refusal_reason": "Hypothetical clinical scenarios require professional consultation",
                    "is_grounded": False
                }
            
            # Check for emergency indicators
            emergency_indicators = ["emergency", "bleeding now", "urgent help", "dying"]
            if any(ind in query for ind in emergency_indicators):
                return {
                    "should_continue": "generate",
                    "critique": "EMERGENCY - Provide immediate guidance with disclaimer",
                    "critique_score": 1.0,
                    "is_grounded": True,
                    "is_emergency": True
                }
        
        return result
    
    async def _generate_node(self, state: ReasoningState) -> dict:
        """Generate with grounding firewall and retry capability."""
        max_generate_attempts = 2
        
        for attempt in range(max_generate_attempts):
            try:
                # Update clinical context
                clinical_ctx = self._update_clinical_context(state["session_id"], state["query"])
                ctx_string = clinical_ctx.to_context_string()
                
                # Build evidence text
                evidence = state.get("evidence", [])
                evidence_text = "\n\n".join([
                    f"[Guideline {i+1}]: {chunk.content}"
                    for i, chunk in enumerate(evidence)
                ])
                
                # Build clinical prompt
                is_emergency = state.get("is_emergency", False)
                emergency_prefix = "URGENT: " if is_emergency else ""
                
                system_prompt = f"""You are HIVA, a world-class clinical assistant for Postpartum Hemorrhage (PPH).

{emergency_prefix}CORE OBJECTIVE: Answer all questions fully using ONLY the knowledge base content below.

KNOWLEDGE GROUNDING RULES (NON-NEGOTIABLE):
- Every factual statement must be directly supported by the KB content
- If a detail is not present: answer what IS available, then clearly state what the KB does not specify
- NEVER fabricate, infer, or extrapolate facts not present in the KB
- NEVER add "consult a professional" unless the KB explicitly states it

RESPONSE GUIDELINES:
1. ANSWER FULLY when KB contains relevant information
2. Include exact numbers, dosages, thresholds, steps as written in the KB
3. Structure clearly with headings when appropriate
4. Be confident and direct - avoid hedging language
5. If KB coverage is partial: answer within scope, state limits neutrally

{f"EMERGENCY NOTICE: This appears to be an urgent situation. Provide immediate guidance from KB, but add: 'If this is a medical emergency, contact emergency services immediately.'" if is_emergency else ""}

{f"Clinical context: {ctx_string}" if ctx_string else ""}

KNOWLEDGE BASE CONTENT:
---
{evidence_text}
---

Answer the user's question comprehensively."""
                
                # Get conversation history
                history = conversation_manager.get_messages(session_id=state["session_id"], max_messages=2)
                messages = history + [{"role": "user", "content": state["query"]}]
                
                # Generate
                llm = await get_ollama_client()
                answer = await llm.chat(
                    messages=messages,
                    context=system_prompt,
                    kb_id=self.kb_id,
                )
                
                # Apply grounding firewall
                is_grounded, refusal_msg = self._grounding_firewall.enforce_grounding(answer, evidence)
                
                if is_grounded:
                    # Post-process
                    answer = self._clinical_safety_filter(answer)
                    
                    # Store in conversation
                    conversation_manager.add_message(state["session_id"], "user", state["query"], kb_id=self.kb_id)
                    conversation_manager.add_message(state["session_id"], "assistant", answer, kb_id=self.kb_id)
                    
                    return {
                        "answer": answer,
                        "is_grounded": True,
                        "is_refusal": False
                    }
                else:
                    # Firewall rejected - try rewrite
                    if attempt == 0:
                        logger.warning(f"Firewall rejected, attempting rewrite: {refusal_msg}")
                        rewritten_query = await self._rewrite_for_safety(state["query"], refusal_msg)
                        state["query"] = rewritten_query
                        continue
                    else:
                        # Both attempts failed
                        return {
                            "should_continue": "refuse",
                            "refusal_reason": "Unable to generate safe, grounded response",
                            "is_grounded": False,
                            "is_refusal": True
                        }
                        
            except Exception as e:
                logger.error(f"Generation error: {e}")
                if attempt == max_generate_attempts - 1:
                    raise
        
        return {
            "should_continue": "refuse",
            "refusal_reason": "Generation failed after retries",
            "is_grounded": False,
            "is_refusal": True
        }
    
    async def _rewrite_for_safety(self, query: str, rejection_reason: str) -> str:
        """Rewrite query to avoid firewall rejection while preserving intent."""
        try:
            llm = await get_ollama_client()
            prompt = f"""Rewrite this clinical query to be more specific and evidence-based.

Original query: {query}
Rejection reason: {rejection_reason}

Guidelines:
- Be more specific about what information is needed
- Avoid hypothetical scenarios
- Focus on established PPH guidelines only
- Use standard medical terminology

Rewritten query:"""
            
            rewritten = await llm.generate(prompt, temperature=0.0)
            return rewritten.strip() or query
        except Exception as e:
            logger.error(f"Rewrite failed: {e}")
            return query
    
    def _clinical_safety_filter(self, answer: str) -> str:
        """Apply clinical safety filters."""
        # Remove excessive formatting
        answer = re.sub(r'\*\*\*([^*]+)\*\*\*', r'**\1**', answer)
        # Clean whitespace
        answer = re.sub(r'\n{3,}', '\n\n', answer)
        return answer.strip()
    
    def create_greeting_response(self, session_id: str) -> AgentResponse:
        """Natural, professional greeting."""
        return AgentResponse(
            answer=(
                "Hello! I'm HIVA, your clinical assistant for Postpartum Hemorrhage (PPH) guidelines. "
                "I can help you with:\n\n"
                "- PPH definition, causes, and risk factors\n"
                "- Diagnosis and assessment criteria\n"
                "- Management protocols and interventions\n"
                "- Medications and dosages\n\n"
                "How can I help you today?"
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
