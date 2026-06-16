"""Pydantic schemas for the public ask gateway (/api/public/ask/*)."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class PublicTenant(BaseModel):
    code: str = Field(..., description="Opaque tenant identifier (organization slug)")
    display_name: str = Field(..., description="Human-readable agency name")
    state: str = Field(..., description="Two-to-twenty char state code (e.g. ZAM)")


class PublicQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    tenant_code: Optional[str] = Field(
        None,
        max_length=100,
        description="If present, routes to this tenant's RAG chatbot (scoped mode). "
                    "If null/empty, answers from HIVA general knowledge.",
    )
    session_id: Optional[str] = Field(
        None,
        max_length=64,
        description="Opaque session token issued by a previous /query call. "
                    "Omit on the first turn; include on follow-ups to retain context.",
    )


class PublicCitation(BaseModel):
    filename: Optional[str] = None
    chunk_index: Optional[int] = None
    content_preview: Optional[str] = None
    score: Optional[float] = None


class PublicQueryResponse(BaseModel):
    answer: str
    mode: Literal["general", "scoped", "clinical_deflect"]
    tenant_code: Optional[str] = None
    sources: List[PublicCitation] = Field(default_factory=list)
    session_id: str
    latency_ms: int


class PublicHealth(BaseModel):
    status: Literal["ok", "degraded", "disabled"]
    redis: Literal["ok", "unavailable"]
    mode: Literal["public-gateway"] = "public-gateway"
