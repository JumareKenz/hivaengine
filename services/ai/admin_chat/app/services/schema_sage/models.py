"""
Pydantic models for Schema Sage.

All models are domain-agnostic — no hardcoded industry, geography, or sector
assumptions in any field name, enum value, or validator.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


# ── Column-level semantic map ──────────────────────────────────────────────────

class ColumnMapEntry(BaseModel):
    physical_column: str
    logical_name: str
    business_label: str
    description: str = ""
    data_type: str = ""
    unit: Optional[str] = None
    is_pii: bool = False
    is_metric: bool = False
    confidence_score: float = Field(default=0.5, ge=0.0, le=1.0)
    needs_review: bool = False


# ── Table-level semantic map ───────────────────────────────────────────────────

class SemanticMapEntry(BaseModel):
    physical_table: str
    logical_entity: str
    description: str = ""
    domain_tags: List[str] = Field(default_factory=list)
    example_questions: List[str] = Field(default_factory=list)
    onboarding_status: str = "auto_mapped"
    # auto_mapped | wizard_complete | stale | needs_review
    columns: List[ColumnMapEntry] = Field(default_factory=list)


# ── Onboarding payload (inbound from integration bridge) ──────────────────────

class RawColumn(BaseModel):
    name: str
    type: str
    nullable: bool = True
    is_primary_key: bool = False
    key: str = ""


class RawForeignKey(BaseModel):
    column: str
    ref_table: str
    ref_column: str


class RawTable(BaseModel):
    name: str
    columns: List[RawColumn] = Field(default_factory=list)
    row_count: int = 0
    estimated_rows: int = 0
    foreign_keys: List[RawForeignKey] = Field(default_factory=list)

    @property
    def effective_row_count(self) -> int:
        return self.row_count or self.estimated_rows


class RawSchema(BaseModel):
    tables: List[RawTable] = Field(default_factory=list)


class OnboardPayload(BaseModel):
    connection_id: str
    org_id: str
    org_name: str = ""
    db_type: str = "mysql"
    raw_schema: RawSchema = Field(default_factory=RawSchema, alias="schema")

    model_config = {"populate_by_name": True}


class OnboardResult(BaseModel):
    status: str
    connection_id: str
    mapping_count: int
    low_confidence_count: int
    onboarding_status: str
    wizard_required: bool


# ── Query context (retrieved at query time) ────────────────────────────────────

class RelevantColumn(BaseModel):
    physical: str
    logical: str
    business_label: str
    description: str = ""
    is_pii: bool = False
    is_metric: bool = False
    unit: Optional[str] = None


class RelevantTable(BaseModel):
    physical: str
    logical: str
    description: str = ""
    columns: List[RelevantColumn] = Field(default_factory=list)


class GlossaryEntry(BaseModel):
    term: str
    definition: str
    physical_mapping: Optional[Any] = None
    synonyms: List[str] = Field(default_factory=list)


class FewShotExample(BaseModel):
    question: str
    sql: str
    explanation: str = ""


class SageContext(BaseModel):
    relevant_tables: List[RelevantTable] = Field(default_factory=list)
    glossary_entries: List[GlossaryEntry] = Field(default_factory=list)
    few_shot_examples: List[FewShotExample] = Field(default_factory=list)
    sage_confidence: float = 0.0
    fallback_mode: bool = True
    used_mapping_ids: List[str] = Field(default_factory=list)


# ── Rewrite result ─────────────────────────────────────────────────────────────

class RewriteResult(BaseModel):
    success: bool
    rewritten_sql: Optional[str] = None
    explanation: str = ""
    clarification_needed: Optional[str] = None
    attempt_detail: str = ""


# ── Feedback ──────────────────────────────────────────────────────────────────

class FeedbackPayload(BaseModel):
    connection_id: str
    org_id: str
    query_id: Optional[str] = None
    mapping_ids: List[str] = Field(default_factory=list)
    was_successful: bool
    failure_type: Optional[str] = None
    failure_detail: Optional[str] = None


# ── Drift ─────────────────────────────────────────────────────────────────────

class DriftChange(BaseModel):
    drift_type: str  # breaking | additive | cosmetic
    affected_object: str
    change_description: str
    old_value: Optional[Any] = None
    new_value: Optional[Any] = None


class DriftReport(BaseModel):
    connection_id: str
    org_id: str
    breaking: List[DriftChange] = Field(default_factory=list)
    additive: List[DriftChange] = Field(default_factory=list)
    cosmetic: List[DriftChange] = Field(default_factory=list)

    @property
    def has_breaking(self) -> bool:
        return len(self.breaking) > 0

    @property
    def total_changes(self) -> int:
        return len(self.breaking) + len(self.additive) + len(self.cosmetic)


# ── Wizard ────────────────────────────────────────────────────────────────────

class WizardMessage(BaseModel):
    role: str  # user | assistant
    content: str


class WizardResponse(BaseModel):
    response: str
    phase: str
    current_item_index: int
    items_reviewed: int
    items_total: int
    progress_pct: float
    session_complete: bool = False
