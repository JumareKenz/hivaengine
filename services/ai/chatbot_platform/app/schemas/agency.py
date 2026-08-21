"""Agency self-service schemas for state health administrators."""

from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Any
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class DocumentCategory(str, Enum):
    """Document categories for organizational purposes."""
    POLICY = "policy"
    FAQ = "faq"
    FORM = "form"
    GUIDELINE = "guideline"
    REPORT = "report"
    OTHER = "other"


class AgencySignupRequest(BaseModel):
    """Self-service: creates a brand-new Organization and its first org_admin User atomically."""
    org_name: str = Field(..., min_length=2, max_length=255)
    state_code: str = Field(..., min_length=2, max_length=20)
    admin_email: str = Field(..., min_length=5, max_length=255)
    admin_password: str = Field(..., min_length=8)
    admin_display_name: str = Field(..., min_length=1, max_length=255)


class AgencyUserLogin(BaseModel):
    """Agency user login request."""
    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=8)
    state_code: Optional[str] = Field(None, min_length=2, max_length=10)


class AgencyUserResponse(BaseModel):
    """Agency user login response."""
    access_token: str
    refresh_token: str
    user_id: UUID
    display_name: str
    org_id: UUID
    org_name: str
    state_code: str
    role: str
    expires_in: int = 3600


class UserInviteRequest(BaseModel):
    """org_admin-only: invite a new team member by email."""
    email: str = Field(..., min_length=5, max_length=255)
    display_name: str = Field(..., min_length=1, max_length=255)
    role: str = Field("org_viewer", description="org_admin | org_viewer")

    @field_validator("role")
    @classmethod
    def _valid_role(cls, v: str) -> str:
        if v not in ("org_admin", "org_viewer"):
            raise ValueError("role must be 'org_admin' or 'org_viewer'")
        return v


class UserInviteResponse(BaseModel):
    user_id: UUID
    email: str
    role: str
    invite_expires_at: datetime


class UserAcceptInviteRequest(BaseModel):
    token: str = Field(..., min_length=1)
    password: str = Field(..., min_length=8)


class UserSummary(BaseModel):
    id: UUID
    email: str
    display_name: str
    role: str
    is_active: bool
    invited_at: Optional[datetime] = None
    accepted_at: Optional[datetime] = None
    created_at: datetime


class UserUpdateMeRequest(BaseModel):
    display_name: Optional[str] = Field(None, min_length=1, max_length=255)
    password: Optional[str] = Field(None, min_length=8)


class UnifiedUploadOut(BaseModel):
    """One row in the unified Upload Manager view — normalizes across the two genuinely separate
    backend upload systems (structured datasets on the orchestrator, RAG documents on this
    service) rather than pretending they're one system. `status` is normalized to
    processing|ready|failed|partial across both; `upload_type` tells the frontend which detail
    fields (row_count vs chunk_count) apply."""
    upload_id: str
    filename: str
    upload_type: str  # "structured" | "document"
    status: str
    report_type: Optional[str] = None
    row_count: Optional[int] = None
    chunk_count: Optional[int] = None
    created_at: datetime
    # Display name where resolvable (structured uploads: the orchestrator only knows the
    # uploader's user id, resolved here against this org's own Users table). None for document
    # uploads — the `documents` table doesn't record an uploader today; that's a separate,
    # unscoped gap, not silently faked with a lookup that would always return a name.
    uploaded_by: Optional[str] = None


class ChatbotTemplate(str, Enum):
    """Pre-configured chatbot templates."""
    BLANK = "blank"
    OSUN_LEGACY = "osun_legacy"
    ZAMFARA_LEGACY = "zamfara_legacy"
    IMO_LEGACY = "imo_legacy"
    KEBBI_LEGACY = "kebbi_legacy"


class PersonaConfig(BaseModel):
    """Chatbot persona configuration."""
    system_prompt: Optional[str] = Field(
        None,
        description="System prompt defining chatbot behavior"
    )
    welcome_message: str = Field(
        default="Hello! How can I help you today?",
        max_length=500
    )
    fallback_message: str = Field(
        default="I don't have information about that. Please contact support.",
        max_length=500
    )
    brand_color: str = Field(
        default="#2563eb",
        pattern=r"^#[0-9a-fA-F]{6}$"
    )


class RAGConfig(BaseModel):
    """RAG engine configuration."""
    temperature: float = Field(default=0.1, ge=0.0, le=1.0)
    top_k: int = Field(default=7, ge=1, le=20)
    min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    enable_citations: bool = True
    enable_grounding: bool = True
    strict_domain: bool = True


class AgencyChatbotCreate(BaseModel):
    """Create chatbot request from agency dashboard."""
    name: str = Field(..., min_length=2, max_length=255)
    template: ChatbotTemplate = Field(default=ChatbotTemplate.BLANK)
    persona: PersonaConfig = Field(default_factory=PersonaConfig)
    rag_config: RAGConfig = Field(default_factory=RAGConfig)
    domain_keywords: Optional[List[str]] = Field(default=None, max_length=50)
    
    @field_validator('domain_keywords')
    @classmethod
    def validate_keywords(cls, v):
        if v is not None:
            # Remove duplicates while preserving order
            seen = set()
            return [x for x in v if not (x in seen or seen.add(x))]
        return v


class AgencyChatbotResponse(BaseModel):
    """Chatbot creation response."""
    id: UUID
    name: str
    slug: str
    status: str
    embed_url: str
    widget_code: str
    direct_link: str
    created_at: datetime
    
    model_config = {"from_attributes": True}


class DocumentUploadResponse(BaseModel):
    """Document upload response."""
    document_id: UUID
    status: str
    job_id: str
    estimated_time_seconds: int
    message: str = "Document accepted for processing"


class DocumentStatusResponse(BaseModel):
    """Document processing status."""
    document_id: UUID
    filename: str
    status: str  # pending, processing, ready, failed
    progress_percent: int = Field(ge=0, le=100)
    chunk_count: Optional[int] = None
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    
    model_config = {"from_attributes": True}


class DocumentMetadata(BaseModel):
    """Document metadata for upload."""
    title: Optional[str] = Field(None, max_length=255)
    category: DocumentCategory = DocumentCategory.OTHER
    description: Optional[str] = Field(None, max_length=1000)
    tags: Optional[List[str]] = Field(default_factory=list, max_length=10)
    
    @field_validator('tags')
    @classmethod
    def validate_tags(cls, v):
        if v is None:
            return []
        return [tag.strip().lower()[:30] for tag in v[:10]]


class BatchUploadRequest(BaseModel):
    """Batch document upload request."""
    documents: List[DocumentMetadata] = Field(..., max_length=10)


class BatchUploadResponse(BaseModel):
    """Batch upload response."""
    batch_id: str
    total_documents: int
    accepted: int
    rejected: int
    jobs: List[DocumentUploadResponse]


class EmbedCodeResponse(BaseModel):
    """Embed code generation response."""
    chatbot_id: UUID
    chatbot_name: str
    slug: str
    iframe_url: str
    script_tag: str
    direct_link: str
    qr_code_svg: Optional[str] = None  # Base64 encoded SVG


class AnalyticsSummary(BaseModel):
    """Chatbot analytics summary."""
    chatbot_id: UUID
    total_conversations: int
    total_messages: int
    unique_users: int
    avg_conversation_duration_seconds: float
    satisfaction_score: Optional[float] = None
    top_queries: List[Dict[str, Any]]
    period_start: datetime
    period_end: datetime


class AuditLogEntry(BaseModel):
    """Audit log entry for compliance."""
    id: UUID
    timestamp: datetime
    org_id: UUID
    user_id: Optional[UUID]
    action: str  # CREATE_CHATBOT, UPLOAD_DOC, DELETE_DOC, etc.
    resource_type: str
    resource_id: Optional[UUID]
    ip_address: Optional[str]
    user_agent: Optional[str]
    success: bool
    details: Optional[Dict[str, Any]]
    
    model_config = {"from_attributes": True}


class ValidationResult(BaseModel):
    """Document validation result."""
    valid: bool
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    file_hash: Optional[str] = None
    detected_mime_type: Optional[str] = None
    file_size_bytes: Optional[int] = None


class ProcessingProgress(BaseModel):
    """Document processing progress."""
    job_id: str
    status: str  # queued, scanning, parsing, chunking, embedding, indexing, complete, failed
    progress_percent: int
    current_step: str
    estimated_seconds_remaining: Optional[int] = None
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Chatbot update (PATCH)
# ---------------------------------------------------------------------------

class ChatbotUpdateRequest(BaseModel):
    """Partial-update payload for PATCH /agency/chatbots/{id}."""
    name: Optional[str] = Field(None, min_length=2, max_length=255)
    system_prompt: Optional[str] = None
    welcome_message: Optional[str] = Field(None, max_length=500)
    fallback_message: Optional[str] = Field(None, max_length=500)
    brand_color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
    temperature: Optional[float] = Field(None, ge=0.0, le=1.0)
    top_k: Optional[int] = Field(None, ge=1, le=20)
    min_confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    enable_citations: Optional[bool] = None
    enable_grounding: Optional[bool] = None
    strict_domain: Optional[bool] = None


# ---------------------------------------------------------------------------
# Conversations summary (used by Insights page)
# ---------------------------------------------------------------------------

class ConversationSummary(BaseModel):
    """Lightweight conversation row returned by the Insights page."""
    id: UUID
    external_user_id: Optional[str]
    channel: str
    message_count: int
    satisfaction_rating: Optional[int]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Support tickets
# ---------------------------------------------------------------------------

class SupportTicketCreate(BaseModel):
    """Create a support ticket from the agency dashboard."""
    subject: str = Field(..., min_length=5, max_length=255)
    message: str = Field(..., min_length=10, max_length=5000)
    priority: str = Field(default="low", pattern="^(low|medium|high|critical)$")


class SupportTicketResponse(BaseModel):
    """Acknowledgement returned after ticket creation."""
    ticket_id: str
    subject: str
    priority: str
    status: str = "open"
    created_at: datetime
    estimated_response_hours: int


# ---------------------------------------------------------------------------
# Quality metrics (Insights > Response Quality)
# ---------------------------------------------------------------------------

class QualityMetrics(BaseModel):
    grounded_pct: float = Field(description="% of assistant messages that were grounded")
    hallucination_rate: float = Field(description="% of assistant messages that were NOT grounded")
    avg_satisfaction: Optional[float] = Field(description="Mean satisfaction rating (1-5), null if no ratings")
    avg_session_length_msgs: float = Field(description="Average number of messages per conversation")


# ---------------------------------------------------------------------------
# Behaviour anomalies (Insights > Behaviour Anomalies)
# ---------------------------------------------------------------------------

class FlaggedSession(BaseModel):
    conversation_id: UUID
    flag_reason: str
    created_at: datetime

    model_config = {"from_attributes": True}


class AnomaliesResponse(BaseModel):
    flagged_sessions: List[FlaggedSession]
    refusal_rate: float = Field(description="% of assistant turns that returned no answer")
    unusual_patterns: List[str]


# ---------------------------------------------------------------------------
# Support ticket read schemas (returned from DB)
# ---------------------------------------------------------------------------

class SupportTicketDetail(BaseModel):
    """Full ticket detail, returned from the database."""
    ticket_id: str          # maps to ticket_number for API consistency
    id: UUID
    subject: str
    message: str
    priority: str
    status: str
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime] = None
    estimated_response_hours: int

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Analytics schemas (org-wide, agency-auth)
# ---------------------------------------------------------------------------

class AnalyticsSummaryResponse(BaseModel):
    """KPI summary for the analytics dashboard."""
    total_conversations: int
    total_queries: int
    avg_response_time_ms: int
    satisfaction_rate: float
    # Period-over-period deltas
    change_conversations_pct: float
    change_queries_pct: float
    change_response_time_ms: int   # negative = faster
    change_satisfaction_pct: float


class TopQueryItem(BaseModel):
    query: str
    count: int
    category: str


class IntentItem(BaseModel):
    intent: str
    count: int
    percent: float


class HourlyActivityItem(BaseModel):
    hour: str           # "00:00" … "23:00"
    conversations: int
