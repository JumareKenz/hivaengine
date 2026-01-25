"""
Base agent interface for HIVA chatbots.

All agents implement the same interface for consistent behavior.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Optional

from app.agents.schemas import (
    AgentResponse,
    Citation,
    ConfidenceLevel,
    RetrievedChunk,
)

logger = logging.getLogger(__name__)


class BaseAgent(ABC):
    """
    Base class for all HIVA agents.

    Implements evidence-first response pipeline:
    1. Classify query
    2. Retrieve evidence
    3. Validate evidence quality
    4. Generate grounded response OR safe refusal
    5. Attach citations and confidence
    """

    # Minimum relevance score to consider evidence valid
    MIN_EVIDENCE_SCORE: float = 0.3

    # Minimum number of relevant chunks for confident answer
    MIN_EVIDENCE_COUNT: int = 1

    def __init__(self, kb_id: str, kb_name: str):
        self.kb_id = kb_id
        self.kb_name = kb_name

    @abstractmethod
    async def retrieve(self, query: str, top_k: int = 5) -> list[RetrievedChunk]:
        """Retrieve relevant evidence chunks."""
        pass

    @abstractmethod
    async def generate(
        self,
        query: str,
        evidence: list[RetrievedChunk],
        session_id: str,
    ) -> str:
        """Generate answer from evidence. Must be grounded."""
        pass

    def classify_query(self, query: str) -> dict:
        """
        Classify query type.

        Returns dict with:
        - is_greeting: bool
        - is_thanks: bool
        - is_ambiguous: bool
        - needs_retrieval: bool
        """
        q = query.lower().strip()

        is_greeting = any(q.startswith(g) for g in [
            "hi", "hello", "hey", "good morning", "good afternoon", "good evening"
        ])
        is_thanks = any(t in q for t in ["thank", "thanks", "appreciate"])
        is_ambiguous = len(q.split()) < 3 and not is_greeting and not is_thanks

        return {
            "is_greeting": is_greeting,
            "is_thanks": is_thanks,
            "is_ambiguous": is_ambiguous,
            "needs_retrieval": not is_greeting and not is_thanks and not is_ambiguous,
        }

    def validate_evidence(self, chunks: list[RetrievedChunk]) -> tuple[bool, ConfidenceLevel, list[RetrievedChunk]]:
        """
        Validate evidence quality.

        Returns:
            (is_sufficient, confidence_level, filtered_chunks)
        """
        if not chunks:
            return False, ConfidenceLevel.NONE, []

        # Filter by minimum score
        valid = [c for c in chunks if c.relevance_score >= self.MIN_EVIDENCE_SCORE]

        if not valid:
            return False, ConfidenceLevel.NONE, []

        # Determine confidence based on scores
        avg_score = sum(c.relevance_score for c in valid) / len(valid)
        top_score = max(c.relevance_score for c in valid)

        if top_score >= 0.7 and len(valid) >= 2:
            confidence = ConfidenceLevel.HIGH
        elif top_score >= 0.5 or (avg_score >= 0.4 and len(valid) >= 2):
            confidence = ConfidenceLevel.MEDIUM
        elif top_score >= 0.3:
            confidence = ConfidenceLevel.LOW
        else:
            confidence = ConfidenceLevel.NONE

        is_sufficient = len(valid) >= self.MIN_EVIDENCE_COUNT and confidence != ConfidenceLevel.NONE

        return is_sufficient, confidence, valid

    def create_refusal(
        self,
        query: str,
        session_id: str,
        reason: str = "Insufficient evidence in knowledge base",
    ) -> AgentResponse:
        """Create a safe refusal response."""
        return AgentResponse(
            answer=f"I don't have enough information to answer this question accurately. {reason}. Please consult with a specialist or contact the Agency directly.",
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
        """Create a greeting response."""
        return AgentResponse(
            answer=f"Hello! I'm here to help you with information about {self.kb_name}. How can I assist you today?",
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )

    def create_thanks_response(self, session_id: str) -> AgentResponse:
        """Create a thanks response."""
        return AgentResponse(
            answer=f"You're welcome! If you have any other questions about {self.kb_name}, feel free to ask.",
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
    ) -> AgentResponse:
        """
        Main entry point: process a query through the evidence-first pipeline.

        1. Classify query
        2. Handle special cases (greeting, thanks)
        3. Retrieve evidence
        4. Validate evidence
        5. Generate response OR refusal
        """
        start_time = time.time()

        query = (query or "").strip()
        if not query:
            return self.create_refusal(query, session_id, "Empty query")

        # Classify
        classification = self.classify_query(query)

        if classification["is_greeting"]:
            return self.create_greeting_response(session_id)

        if classification["is_thanks"]:
            return self.create_thanks_response(session_id)

        if classification["is_ambiguous"]:
            return self.create_refusal(
                query, session_id,
                "Your question is too brief. Please provide more details"
            )

        # Retrieve evidence
        try:
            chunks = await self.retrieve(query, top_k)
        except Exception as e:
            logger.error(f"Retrieval error: {e}")
            return self.create_refusal(query, session_id, "Error retrieving information")

        # Validate evidence
        is_sufficient, confidence, valid_chunks = self.validate_evidence(chunks)

        if not is_sufficient:
            response = self.create_refusal(
                query, session_id,
                "No relevant information found in the knowledge base"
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
        citations = [chunk.to_citation() for chunk in valid_chunks[:3]]

        # Calculate confidence score
        confidence_score = sum(c.relevance_score for c in valid_chunks) / len(valid_chunks) if valid_chunks else 0.0

        response = AgentResponse(
            answer=answer,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            citations=citations,
            confidence=confidence,
            confidence_score=min(confidence_score, 1.0),
            is_grounded=True,
            is_refusal=False,
            evidence_count=len(valid_chunks),
            processing_time_ms=(time.time() - start_time) * 1000,
        )

        return response
