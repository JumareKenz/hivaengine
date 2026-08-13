"""
`data.correct_dataset_vocabulary` — fixes a wrong or missing `src` schema vocabulary suggestion
(app/core/report_classification.py::suggest_dataset_vocabulary) on an already-ingested structured
dataset, mirroring `structured_dataset_correction.py`'s "upload pipeline guessed, admin corrects
after the fact" shape (see that module's docstring and app/api/v2/data_uploads.py's own module
docstring for why this platform corrects after ingestion rather than blocking on a two-phase
preview/confirm upload flow).

Deliberately simpler than PHI-classification correction: relabeling a column or renaming its
org-unit role is never a lossy transform — there is no "only one direction is safe" constraint here,
since correcting a display name or unit doesn't touch `structured_dataset_rows` at all, only the
descriptive metadata on `StructuredDataset`/`StructuredDatasetColumn`. No approval gate for the same
reason: this never turns protected data back into raw data, so there's no additional PHI exposure to
gate — matching structured_dataset_correction.py's own reasoning for skipping one.
"""

import time
import uuid
from typing import ClassVar

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.database import async_session
from app.core.phi_taxonomy import is_safe_grouping_column
from app.fabric.adapters import resolve_internal_tenant_id
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)


class ColumnVocabularyCorrection(BaseModel):
    column_name: str = Field(min_length=1)
    display_name: str | None = None
    unit: str | None = None


class CorrectDatasetVocabularyInput(BaseModel):
    dataset_id: str = Field(min_length=1)
    org_unit_column: str | None = Field(
        default=None,
        description="Column name to set as the org-unit-level dimension, or the literal empty "
        "string to clear it. Omit (null) to leave the current value unchanged.",
    )
    clear_org_unit_column: bool = False
    columns: list[ColumnVocabularyCorrection] = Field(default_factory=list)


class CorrectDatasetVocabularyOutput(BaseModel):
    org_unit_column: str | None
    columns_updated: int = 0


class CorrectDatasetVocabularyCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.correct_dataset_vocabulary",
        version="0.1.0",
        title="Correct an uploaded dataset's src schema vocabulary",
        description=(
            "Fixes a wrong or missing org-unit-level column, metric display name, or metric unit "
            "on an already-ingested structured dataset — the same after-the-fact correction shape "
            "data.correct_upload_classification uses for PHI classification, but for descriptive "
            "vocabulary metadata rather than a privacy decision. Never touches stored row data."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin"],
            mutating=True,
            requires_approval=False,
        ),
        tags=["hivadox", "upload-manager", "vocabulary"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Hivadox Insight Engine)",
        input_model=CorrectDatasetVocabularyInput,
        output_model=CorrectDatasetVocabularyOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = CorrectDatasetVocabularyInput.model_validate(request.payload)
        started = time.monotonic()

        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
        if internal_tenant_id is None:
            raise PermissionDenied(
                f"Tenant {ctx.tenant_id!r} is not registered with this service.", tenant_id=ctx.tenant_id
            )
        tenant_uuid = uuid.UUID(internal_tenant_id)

        try:
            dataset_uuid = uuid.UUID(parsed.dataset_id)
        except ValueError:
            raise InvalidCapabilityInput(f"{parsed.dataset_id!r} is not a valid dataset id.")

        async with async_session() as session:
            dataset = await session.get(StructuredDataset, dataset_uuid)
            # Deliberately worded identically whether the dataset doesn't exist or belongs to
            # another tenant — same convention as structured_dataset_correction.py.
            if dataset is None or dataset.tenant_id != tenant_uuid:
                raise InvalidCapabilityInput(f"Dataset {parsed.dataset_id!r} does not exist.")

            all_columns = (
                await session.execute(
                    select(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id == dataset_uuid)
                )
            ).scalars().all()
            by_name = {c.column_name: c for c in all_columns}

            if parsed.clear_org_unit_column:
                dataset.org_unit_column = None
            elif parsed.org_unit_column is not None:
                if parsed.org_unit_column == "":
                    dataset.org_unit_column = None
                else:
                    target = by_name.get(parsed.org_unit_column)
                    if target is None:
                        raise InvalidCapabilityInput(
                            f"Dataset {parsed.dataset_id!r} has no column named {parsed.org_unit_column!r}."
                        )
                    if not is_safe_grouping_column(target.classification, target.transform_strategy):
                        raise InvalidCapabilityInput(
                            f"Column {parsed.org_unit_column!r} is classified {target.classification!r} "
                            f"(transform {target.transform_strategy!r}) — not safe to use as an "
                            "org-unit-level grouping dimension. Only non-identifying columns, or "
                            "geography-generalized quasi-identifiers, are accepted."
                        )
                    dataset.org_unit_column = parsed.org_unit_column

            columns_updated = 0
            for correction in parsed.columns:
                target = by_name.get(correction.column_name)
                if target is None:
                    raise InvalidCapabilityInput(
                        f"Dataset {parsed.dataset_id!r} has no column named {correction.column_name!r}."
                    )
                if correction.display_name is not None:
                    target.semantic_label = correction.display_name
                if correction.unit is not None:
                    target.unit = correction.unit or None
                columns_updated += 1

            await session.commit()
            org_unit_column = dataset.org_unit_column

        output = CorrectDatasetVocabularyOutput(org_unit_column=org_unit_column, columns_updated=columns_updated)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Writes this host's own database; no upstream.")


def build_capabilities() -> list[CorrectDatasetVocabularyCapability]:
    return [CorrectDatasetVocabularyCapability()]
