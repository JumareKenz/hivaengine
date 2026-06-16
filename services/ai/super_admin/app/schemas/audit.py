"""Audit log schemas."""

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel


class AuditLogEntry(BaseModel):
    id: uuid.UUID
    admin_id: Optional[uuid.UUID]
    admin_email: str
    action: str
    resource_type: str
    resource_id: Optional[str]
    request_method: str
    request_path: str
    ip_address: Optional[str]
    old_value: Optional[Dict[str, Any]]
    new_value: Optional[Dict[str, Any]]
    success: bool
    error_message: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


class AuditLogFilter(BaseModel):
    admin_email: Optional[str] = None
    action: Optional[str] = None
    resource_type: Optional[str] = None
    success: Optional[bool] = None
    from_date: Optional[datetime] = None
    to_date: Optional[datetime] = None
