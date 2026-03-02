"""Document schemas."""

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel

from app.models.document import DocumentStatus


class DocumentResponse(BaseModel):
    id: UUID
    chatbot_id: UUID
    filename: str
    content_type: str
    file_size: int
    file_hash: str
    status: DocumentStatus
    error_message: Optional[str]
    chunk_count: int
    page_count: Optional[int]
    processing_time_ms: Optional[int]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
