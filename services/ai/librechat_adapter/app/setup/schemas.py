"""Request/response shapes for the self-service setup flow. Field names mirror the real
upstream schemas 1:1 (AddConnectionRequest, Dhis2ConnectionIn, OrgConnectionIn) so this layer
stays a thin proxy rather than inventing its own connection model."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, EmailStr, Field


class OtpRequestIn(BaseModel):
    email: EmailStr


class OtpVerifyIn(BaseModel):
    email: EmailStr
    code: str = Field(min_length=6, max_length=6)


class OtpVerifyOut(BaseModel):
    setup_token: str


class TokenIn(BaseModel):
    email: EmailStr


class TokenOut(BaseModel):
    setup_token: str


class AccountIn(BaseModel):
    setup_token: str
    org_name: str = Field(min_length=2, max_length=255)


class AccountOut(BaseModel):
    org_id: str
    api_key: str
    usage_note: str


class HivaLinkConnectionIn(BaseModel):
    setup_token: str
    api_key: str
    display_name: str = Field(min_length=1, max_length=255)
    db_type: Literal["mysql", "postgresql", "sqlite", "mongodb"]
    host: str
    port: int = Field(ge=1, le=65535)
    database_name: str
    username: str
    password: str
    ssl_mode: Literal["disable", "require", "verify-ca", "verify-full"] = "require"


class Dhis2ConnectionIn(BaseModel):
    setup_token: str
    api_key: str
    display_name: str = Field(min_length=1, max_length=255)
    dhis2_url: str
    username: str
    password: str


class HivadoxChatbotIn(BaseModel):
    setup_token: str
    api_key: str
    name: str = Field(min_length=1, max_length=255)
    description: Optional[str] = None


class HivadoxChatbotOut(BaseModel):
    chatbot_id: str
    slug: str
    public_chat_url: str


class HivaTraceConnectionIn(BaseModel):
    setup_token: str
    api_key: str
    org_id: str
    display_name: str = Field(min_length=1, max_length=255)
    db_type: Literal["mysql", "postgresql", "mongodb"] = "mysql"
    host: str
    port: int = Field(ge=1, le=65535)
    database_name: str
    username: str
    password: str
    ssl_mode: Literal["disable", "require", "verify-full"] = "require"


class ConnectionOut(BaseModel):
    connection_id: str
    status: str
    usage_note: str
    curl_example: str
