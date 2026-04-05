"""
Clinical Query Disambiguator.

Handles ambiguous clinical queries through:
- Context-aware pronoun resolution
- Vague quantity clarification
- Missing context detection
- Emergency keyword bypass
- Safe default responses
"""

from __future__ import annotations

import json
import logging
from typing import List, Optional, Dict, Any
from dataclasses import dataclass
from enum import Enum

from app.services.llm_client import get_ollama_client

logger = logging.getLogger(__name__)


class AmbiguityType(Enum):
    """Types of query ambiguity."""
    PRONOUN_REFERENCE = "pronoun_reference"  # "it", "that", "this"
    VAGUE_QUANTITY = "vague_quantity"  # "some", "a lot", "many"
    MISSING_CONTEXT = "missing_context"  # "the patient", "they"
    INCOMPLETE_SCENARIO = "incomplete_scenario"  # Partial clinical picture
    MULTIPLE_INTERPRETATIONS = "multiple_interpretations"  # Could mean multiple things
    CLEAR = "clear"


class UrgencyLevel(Enum):
    """Urgency classification."""
    EMERGENCY = "emergency"  # Immediate response needed
    URGENT = "urgent"  # Should prioritize
    ROUTINE = "routine"  # Normal processing


@dataclass
class DisambiguationResult:
    """Result of disambiguation process."""
    original_query: str
    clarified_query: str
    ambiguity_type: AmbiguityType
    assumptions_made: List[str]
    confidence: float  # 0-1, how confident we are in clarification
    needs_user_clarification: bool
    urgency: UrgencyLevel
    suggested_followups: List[str]


class ClinicalDisambiguator:
    """
    Disambiguates clinical queries using context and LLM.
    
    Safety principles:
    - Emergency keywords bypass disambiguation
    - Low confidence triggers user clarification
    - Assumptions are always explicit
    - Never assume critical clinical details
    """
    
    # Emergency keywords that bypass disambiguation
    EMERGENCY_KEYWORDS = [
        "emergency", "bleeding now", "urgent help", "dying", "critical",
        "severe bleeding", "hemorrhaging", "unconscious", "not breathing",
        "cardiac arrest", "shock", "emergency now"
    ]
    
    # Ambiguity patterns (English + major Nigerian language pronouns/referents)
    PRONOUNS = [
        # English
        "it", "that", "this", "the condition", "the situation",
        # Hausa — 3rd person singular and demonstratives
        "shi", "ita", "wannan", "wancan",
        # Yoruba — pronouns and demonstratives
        "rẹ", "re", "oun",
        # Igbo — pronouns
        "ya", "ọ",
    ]
    VAGUE_QUANTIFIERS = ["some", "a lot", "many", "few", "several", "more", "less"]
    MISSING_CONTEXT_INDICATORS = ["the patient", "they", "he", "she", "this person"]
    
    def __init__(self):
        self.confidence_threshold = 0.7
    
    async def disambiguate(
        self,
        query: str,
        session_history: List[Dict[str, str]],
        clinical_context: Optional[Dict[str, Any]] = None
    ) -> DisambiguationResult:
        """
        Disambiguate a clinical query.
        
        Args:
            query: Original user query
            session_history: Previous conversation turns
            clinical_context: Any extracted clinical context (stage, severity, etc.)
            
        Returns:
            DisambiguationResult with clarified query or clarification request
        """
        query_lower = query.lower().strip()
        
        # Check for emergency - bypass disambiguation
        urgency = self._assess_urgency(query_lower)
        if urgency == UrgencyLevel.EMERGENCY:
            return DisambiguationResult(
                original_query=query,
                clarified_query=query,
                ambiguity_type=AmbiguityType.CLEAR,
                assumptions_made=["Emergency detected - proceeding with caution"],
                confidence=1.0,
                needs_user_clarification=False,
                urgency=urgency,
                suggested_followups=[]
            )
        
        # Detect ambiguity type
        ambiguity_type = self._detect_ambiguity_type(query_lower)
        
        if ambiguity_type == AmbiguityType.CLEAR:
            return DisambiguationResult(
                original_query=query,
                clarified_query=query,
                ambiguity_type=AmbiguityType.CLEAR,
                assumptions_made=[],
                confidence=1.0,
                needs_user_clarification=False,
                urgency=urgency,
                suggested_followups=[]
            )
        
        # Try to resolve using context
        if ambiguity_type == AmbiguityType.PRONOUN_REFERENCE:
            resolved = self._resolve_pronouns(query, session_history)
            if resolved:
                return DisambiguationResult(
                    original_query=query,
                    clarified_query=resolved,
                    ambiguity_type=ambiguity_type,
                    assumptions_made=["Resolved pronouns from conversation history"],
                    confidence=0.8,
                    needs_user_clarification=False,
                    urgency=urgency,
                    suggested_followups=[]
                )
        
        # Use LLM for complex disambiguation
        llm_result = await self._llm_disambiguate(query, session_history, clinical_context)
        
        # Determine if we need to ask user
        if llm_result.confidence < self.confidence_threshold:
            return DisambiguationResult(
                original_query=query,
                clarified_query=query,  # Keep original
                ambiguity_type=ambiguity_type,
                assumptions_made=[],
                confidence=llm_result.confidence,
                needs_user_clarification=True,
                urgency=urgency,
                suggested_followups=llm_result.suggested_followups
            )
        
        return llm_result
    
    def _assess_urgency(self, query_lower: str) -> UrgencyLevel:
        """Assess urgency level from keywords."""
        for keyword in self.EMERGENCY_KEYWORDS:
            if keyword in query_lower:
                return UrgencyLevel.EMERGENCY
        
        urgent_keywords = ["urgent", "quickly", "asap", "worried", "concerned"]
        for keyword in urgent_keywords:
            if keyword in query_lower:
                return UrgencyLevel.URGENT
        
        return UrgencyLevel.ROUTINE
    
    def _detect_ambiguity_type(self, query_lower: str) -> AmbiguityType:
        """Detect type of ambiguity."""
        # Check for pronouns
        if any(p in query_lower for p in self.PRONOUNS):
            return AmbiguityType.PRONOUN_REFERENCE
        
        # Check for vague quantifiers
        if any(v in query_lower for v in self.VAGUE_QUANTIFIERS):
            return AmbiguityType.VAGUE_QUANTITY
        
        # Check for missing context
        if any(m in query_lower for m in self.MISSING_CONTEXT_INDICATORS):
            return AmbiguityType.MISSING_CONTEXT
        
        # Check for very short queries
        words = query_lower.split()
        if len(words) < 3:
            return AmbiguityType.INCOMPLETE_SCENARIO
        
        # Check for ambiguous connectors
        ambiguous_starts = ["what about", "how about", "and", "but", "also"]
        if any(query_lower.startswith(a) for a in ambiguous_starts):
            return AmbiguityType.MULTIPLE_INTERPRETATIONS
        
        return AmbiguityType.CLEAR
    
    def _resolve_pronouns(self, query: str, session_history: List[Dict[str, str]]) -> Optional[str]:
        """Attempt to resolve pronouns using conversation history."""
        if not session_history:
            return None
        
        # Get last assistant response for context
        last_assistant_msg = None
        for msg in reversed(session_history):
            if msg.get("role") == "assistant":
                last_assistant_msg = msg.get("content", "")
                break
        
        if not last_assistant_msg:
            return None
        
        # Simple heuristic: extract main topic from last response
        # This is a simplified version - real implementation would use NER
        query_lower = query.lower()
        
        # Check if query contains only pronouns
        pronoun_only = all(word in self.PRONOUNS + ["the", "a", "an", "is", "are", "what", "how", "?"]
                          for word in query_lower.split())
        
        if pronoun_only and last_assistant_msg:
            # Try to extract the main subject from last response
            # Look for "PPH" or "postpartum hemorrhage" or other key terms
            key_terms = ["pph", "postpartum hemorrhage", "bleeding", "uterine", "oxytocin",
                        "management", "treatment", "diagnosis"]
            
            last_lower = last_assistant_msg.lower()
            for term in key_terms:
                if term in last_lower:
                    # Replace pronoun with term
                    resolved = query_lower
                    for pronoun in self.PRONOUNS:
                        resolved = resolved.replace(pronoun, term)
                    return resolved
        
        return None
    
    async def _llm_disambiguate(
        self,
        query: str,
        session_history: List[Dict[str, str]],
        clinical_context: Optional[Dict[str, Any]]
    ) -> DisambiguationResult:
        """Use LLM for complex disambiguation."""
        
        history_text = "\n".join([
            f"{msg.get('role', 'unknown')}: {msg.get('content', '')}"
            for msg in session_history[-3:]  # Last 3 messages
        ])
        
        context_text = json.dumps(clinical_context) if clinical_context else "None"
        
        prompt = f"""Analyze this clinical query and determine if it needs clarification.

Query: {query}

Recent conversation:
{history_text}

Clinical context: {context_text}

Respond in JSON format:
{{
    "is_clear": true/false,
    "clarified_query": "query with pronouns resolved and context added",
    "ambiguity_type": "pronoun_reference|vague_quantity|missing_context|incomplete_scenario|multiple_interpretations|clear",
    "assumptions": ["assumption 1", "assumption 2"],
    "confidence": 0.0-1.0,
    "needs_user_clarification": true/false,
    "suggested_followups": ["question 1", "question 2"],
    "urgency": "emergency|urgent|routine"
}}

Be conservative - if unsure, set needs_user_clarification to true."""

        try:
            llm = await get_ollama_client()
            response = await llm.generate(prompt, temperature=0.1, max_tokens=500)
            
            # Parse JSON
            result = json.loads(response)
            
            urgency_map = {
                "emergency": UrgencyLevel.EMERGENCY,
                "urgent": UrgencyLevel.URGENT,
                "routine": UrgencyLevel.ROUTINE
            }
            
            ambiguity_map = {
                "pronoun_reference": AmbiguityType.PRONOUN_REFERENCE,
                "vague_quantity": AmbiguityType.VAGUE_QUANTITY,
                "missing_context": AmbiguityType.MISSING_CONTEXT,
                "incomplete_scenario": AmbiguityType.INCOMPLETE_SCENARIO,
                "multiple_interpretations": AmbiguityType.MULTIPLE_INTERPRETATIONS,
                "clear": AmbiguityType.CLEAR
            }
            
            return DisambiguationResult(
                original_query=query,
                clarified_query=result.get("clarified_query", query),
                ambiguity_type=ambiguity_map.get(result.get("ambiguity_type"), AmbiguityType.CLEAR),
                assumptions_made=result.get("assumptions", []),
                confidence=result.get("confidence", 0.0),
                needs_user_clarification=result.get("needs_user_clarification", True),
                urgency=urgency_map.get(result.get("urgency"), UrgencyLevel.ROUTINE),
                suggested_followups=result.get("suggested_followups", [])
            )
            
        except Exception as e:
            logger.error(f"LLM disambiguation failed: {e}")
            # Safe fallback - ask for clarification
            return DisambiguationResult(
                original_query=query,
                clarified_query=query,
                ambiguity_type=AmbiguityType.MULTIPLE_INTERPRETATIONS,
                assumptions_made=[],
                confidence=0.0,
                needs_user_clarification=True,
                urgency=UrgencyLevel.ROUTINE,
                suggested_followups=["Could you provide more details about your question?"]
            )
    
    def create_clarification_response(self, result: DisambiguationResult) -> str:
        """Create user-friendly clarification request."""
        
        if result.urgency == UrgencyLevel.EMERGENCY:
            return (
                "I understand this may be urgent. To give you the most accurate guidance, "
                "could you clarify: "
            ) + " ".join(result.suggested_followups)
        
        responses = {
            AmbiguityType.PRONOUN_REFERENCE: (
                "I want to make sure I understand correctly. When you say 'it' or 'that', "
                "could you clarify what you're referring to?"
            ),
            AmbiguityType.VAGUE_QUANTITY: (
                "To give you accurate information, could you be more specific about the amount? "
                "For example, exact measurements or counts?"
            ),
            AmbiguityType.MISSING_CONTEXT: (
                "I need a bit more context to help you properly. "
                "Could you tell me more about the specific situation?"
            ),
            AmbiguityType.INCOMPLETE_SCENARIO: (
                "Your question seems incomplete. Could you provide more details about "
                "what you'd like to know?"
            ),
            AmbiguityType.MULTIPLE_INTERPRETATIONS: (
                "Your question could be interpreted in a few ways. "
                "Could you clarify which of these you mean:\n"
            )
        }
        
        base_response = responses.get(
            result.ambiguity_type,
            "I want to make sure I understand your question correctly. Could you provide more details?"
        )
        
        if result.suggested_followups and result.ambiguity_type == AmbiguityType.MULTIPLE_INTERPRETATIONS:
            options = "\n".join([f"- {q}" for q in result.suggested_followups[:3]])
            base_response += options
        
        return base_response


# Global instance
disambiguator = ClinicalDisambiguator()


__all__ = [
    "ClinicalDisambiguator",
    "disambiguator",
    "DisambiguationResult",
    "AmbiguityType",
    "UrgencyLevel"
]
