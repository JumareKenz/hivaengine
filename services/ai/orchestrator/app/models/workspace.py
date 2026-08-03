import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Workspace(Base):
    """Groups the pieces of ongoing work a user actually refers back to — memories and artifacts
    scoped to it, conversations belonging to it — so "continue working on the maternal mortality
    project" doesn't require re-stating what that project's data/prior analyses were.

    Gives real meaning to `conversations.project_id`, which existed since the very first schema
    migration but was never once populated by any code path in this codebase — this table is the
    entity that column always implied but never had."""

    __tablename__ = "workspaces"

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    name: Mapped[str] = mapped_column(String(255))
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
