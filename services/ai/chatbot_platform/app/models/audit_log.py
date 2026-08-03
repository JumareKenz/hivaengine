"""Audit log model for compliance and security tracking."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, Boolean, text
from sqlalchemy.dialects.postgresql import UUID, JSONB, INET
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AuditLog(Base):
    """Audit log for tracking all agency actions."""
    
    __tablename__ = "audit_logs"
    
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), 
        primary_key=True, 
        default=uuid.uuid4
    )
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        index=True
    )
    
    # Organization and user context
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True,
        index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
        index=True
    )
    user_email: Mapped[str] = mapped_column(String(255), nullable=True)
    
    # Action details
    action: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        index=True,
        comment="Action type: CREATE_CHATBOT, UPLOAD_DOC, DELETE_DOC, etc."
    )
    resource_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="Type of resource: chatbot, document, organization"
    )
    resource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
        index=True
    )
    
    # Request context
    ip_address: Mapped[str] = mapped_column(INET, nullable=True)
    user_agent: Mapped[str] = mapped_column(Text, nullable=True)
    request_path: Mapped[str] = mapped_column(String(500), nullable=True)
    request_method: Mapped[str] = mapped_column(String(10), nullable=True)
    
    # Outcome
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=True)
    
    # Additional details (flexible JSON)
    details: Mapped[dict] = mapped_column(JSONB, nullable=True)
    
    # NDPR compliance fields
    data_subject_consent: Mapped[bool] = mapped_column(
        Boolean, 
        nullable=True,
        comment="Whether explicit consent was obtained for data processing"
    )
    retention_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="When this log entry should be purged per retention policy"
    )
    
    __table_args__ = (
        # Composite indexes for common query patterns
        Index("ix_audit_org_action", "org_id", "action"),
        Index("ix_audit_resource", "resource_type", "resource_id"),
        Index("ix_audit_timestamp_org", "timestamp", "org_id"),
        # GIN index for JSONB queries
        Index("ix_audit_details_gin", "details", postgresql_using="gin"),
    )


class AuditLogger:
    """Helper class for creating audit log entries."""
    
    def __init__(self, db_session):
        self.db = db_session
    
    async def log(
        self,
        org_id: uuid.UUID,
        action: str,
        resource_type: str,
        resource_id: uuid.UUID = None,
        user_id: uuid.UUID = None,
        user_email: str = None,
        ip_address: str = None,
        user_agent: str = None,
        request_path: str = None,
        request_method: str = None,
        success: bool = True,
        error_message: str = None,
        details: dict = None,
        consent_obtained: bool = None,
    ) -> AuditLog:
        """Create an audit log entry."""
        
        # Calculate retention date (7 years for NDPR compliance)
        retention_years = 7
        retention_until = datetime.now(timezone.utc)
        retention_until = retention_until.replace(year=retention_until.year + retention_years)
        
        log_entry = AuditLog(
            org_id=org_id,
            user_id=user_id,
            user_email=user_email,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_path=request_path,
            request_method=request_method,
            success=success,
            error_message=error_message,
            details=details or {},
            data_subject_consent=consent_obtained,
            retention_until=retention_until,
        )
        
        self.db.add(log_entry)
        await self.db.commit()
        
        return log_entry
    
    # Convenience methods for common actions
    async def log_chatbot_create(self, **kwargs):
        return await self.log(action="CREATE_CHATBOT", resource_type="chatbot", **kwargs)
    
    async def log_chatbot_update(self, **kwargs):
        return await self.log(action="UPDATE_CHATBOT", resource_type="chatbot", **kwargs)
    
    async def log_chatbot_delete(self, **kwargs):
        return await self.log(action="DELETE_CHATBOT", resource_type="chatbot", **kwargs)
    
    async def log_document_upload(self, **kwargs):
        return await self.log(action="UPLOAD_DOCUMENT", resource_type="document", **kwargs)
    
    async def log_document_delete(self, **kwargs):
        return await self.log(action="DELETE_DOCUMENT", resource_type="document", **kwargs)
    
    async def log_login(self, **kwargs):
        return await self.log(action="USER_LOGIN", resource_type="user", **kwargs)
    
    async def log_logout(self, **kwargs):
        return await self.log(action="USER_LOGOUT", resource_type="user", **kwargs)
