"""Auth request/response schemas."""

import uuid
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class AdminProfile(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    is_root: bool
    last_login_at: Optional[datetime]
    created_at: datetime

    model_config = {"from_attributes": True}


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10)


class CreateSuperAdminRequest(BaseModel):
    email: EmailStr
    name: str = Field(min_length=2)
    password: str = Field(min_length=10)
    is_root: bool = False


class UpdateSuperAdminRequest(BaseModel):
    name: Optional[str] = None
    is_active: Optional[bool] = None


class SuperAdminListItem(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    is_active: bool
    is_root: bool
    last_login_at: Optional[datetime]
    created_at: datetime

    model_config = {"from_attributes": True}
