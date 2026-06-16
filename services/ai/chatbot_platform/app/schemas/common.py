"""Shared Pydantic schemas."""

from datetime import datetime
from typing import Any, Dict, Generic, List, Optional, TypeVar
from uuid import UUID

from pydantic import BaseModel

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    items: List[T]
    total: int
    page: int
    page_size: int
    pages: int


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    database: str
    timestamp: datetime
    qdrant: Optional[Dict[str, Any]] = None
    indexing_partial_docs: Optional[int] = None


class ErrorResponse(BaseModel):
    detail: str
