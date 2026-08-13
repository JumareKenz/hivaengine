"""Import every model module so they register on Base.metadata before Alembic autogenerate or
Base.metadata.create_all() runs — importing this package is the trigger, individual modules are
never expected to be imported piecemeal for that purpose."""

from app.core.database import Base
from app.models.activity_event import ActivityEvent
from app.models.artifact import Artifact
from app.models.audit import AuditEvent
from app.models.capability_approval import CapabilityApproval
from app.models.capability_state import CapabilityState
from app.models.connection import Connection
from app.models.conversation import Conversation, Message
from app.models.memory import Memory
from app.models.phi_classification import PhiColumnClassification
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.semantic_interpretation import DatasetSemanticInterpretation
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.models.tenant import Tenant
from app.models.workspace import Workspace

__all__ = [
    "Base",
    "Tenant",
    "Conversation",
    "Message",
    "Artifact",
    "Connection",
    "AuditEvent",
    "CapabilityApproval",
    "CapabilityState",
    "Memory",
    "ActivityEvent",
    "Workspace",
    "PhiColumnClassification",
    "PhiTenantKey",
    "PhiTokenVault",
    "StructuredDataset",
    "StructuredDatasetColumn",
    "StructuredDatasetRow",
    "DatasetSemanticInterpretation",
]
