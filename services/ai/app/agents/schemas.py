"""
Shared schemas for HIVA agents.

Backward-compatible: includes all existing fields plus optional enhancements.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class ConfidenceLevel(str, Enum):
    """Confidence levels for responses."""
    HIGH = "high"      # Strong evidence match
    MEDIUM = "medium"  # Decent evidence
    LOW = "low"        # Marginal evidence
    NONE = "none"      # No relevant evidence


class Citation(BaseModel):
    """A citation reference to source material."""
    text: str = Field(description="Cited text snippet")
    source: str = Field(description="Source document/section")
    relevance_score: float = Field(default=0.0, ge=0.0, le=1.0)


class AgentResponse(BaseModel):
    """
    Unified agent response schema.

    Backward-compatible with existing endpoints:
    - Required: answer, session_id, kb_id, kb_name
    - Optional: citations, confidence, etc. (new enhancements)
    """

    # Required (existing contract)
    answer: str
    session_id: str
    kb_id: str
    kb_name: str

    # Optional enhancements (backward compatible)
    citations: Optional[list[Citation]] = None
    confidence: Optional[ConfidenceLevel] = None
    confidence_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    is_grounded: Optional[bool] = None
    is_refusal: Optional[bool] = None
    refusal_reason: Optional[str] = None
    evidence_count: Optional[int] = None
    processing_time_ms: Optional[float] = None

    def to_legacy_dict(self) -> dict:
        """Return only legacy fields for backward compatibility."""
        return {
            "answer": self.answer,
            "session_id": self.session_id,
            "kb_id": self.kb_id,
            "kb_name": self.kb_name,
        }

    def to_full_dict(self) -> dict:
        """Return all fields including enhancements."""
        d = self.to_legacy_dict()
        if self.citations:
            d["citations"] = [c.model_dump() for c in self.citations]
        if self.confidence is not None:
            d["confidence"] = self.confidence.value
        if self.confidence_score is not None:
            d["confidence_score"] = self.confidence_score
        if self.is_grounded is not None:
            d["is_grounded"] = self.is_grounded
        if self.is_refusal is not None:
            d["is_refusal"] = self.is_refusal
        if self.refusal_reason is not None:
            d["refusal_reason"] = self.refusal_reason
        if self.evidence_count is not None:
            d["evidence_count"] = self.evidence_count
        if self.processing_time_ms is not None:
            d["processing_time_ms"] = self.processing_time_ms
        return d


class RetrievedChunk(BaseModel):
    """A chunk of retrieved evidence."""
    content: str
    source: str = ""
    relevance_score: float = 0.0

    def to_citation(self) -> Citation:
        """Convert to citation."""
        # Truncate content for citation
        text = self.content[:200] + "..." if len(self.content) > 200 else self.content
        return Citation(text=text, source=self.source, relevance_score=self.relevance_score)
