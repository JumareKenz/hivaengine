"""
`data.correct_upload_classification` (ADR-011 fast-follow) — fixes a wrong PHI classification on an
already-ingested structured dataset's column, closing the one gap `app/api/v2/data_uploads.py`'s
single-request upload pipeline explicitly disclosed rather than silently deferred.

**Only one direction is safe, and this capability only allows that direction.** A structured
dataset's rows are transformed to their FINAL form at upload time (`apply_column_transform`) —
`GENERALIZE_*` and `REDACT` are lossy by design (the true original value is gone, not recoverable
from `structured_dataset_rows` by any means), and even `PSEUDONYMIZE` — though technically
reversible via the token vault — would mean bulk-decrypting every stored value in the column just to
re-transform it, which is a materially different, higher-exposure operation than "we forgot to
protect this column" and isn't built here.

So: correction is only accepted when the column's CURRENT `transform_strategy` is `PASSTHROUGH` —
the one case where the stored `row_data` values are still the real, original values, and "tightening"
protection is just applying a transform now that should have applied at upload time. Every other
starting strategy is rejected with an explicit, honest error explaining why (re-upload is the only
path), never a silent no-op or a best-effort guess.

No approval gate: unlike `data.reidentify`, this never turns protected data back into raw data — it
only ever moves a column from unprotected to protected, so there is no additional PHI exposure to
gate.
"""

import time
import uuid
from typing import ClassVar

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.database import async_session
from app.core.phi_key_manager import get_or_create_tenant_keys
from app.core.phi_taxonomy import PhiClassification, TransformStrategy
from app.core.phi_token_service import pseudonymize_batch
from app.core.phi_transform_apply import apply_column_transform
from app.core.phi_vault_database import phi_vault_session
from app.fabric.adapters import resolve_internal_tenant_id
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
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


class CorrectUploadClassificationInput(BaseModel):
    dataset_id: str = Field(min_length=1)
    column_name: str = Field(min_length=1)
    new_classification: str
    new_transform_strategy: str


class CorrectUploadClassificationOutput(BaseModel):
    rows_updated: int = 0
    previous_classification: str = ""
    previous_transform_strategy: str = ""


class CorrectUploadClassificationCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.correct_upload_classification",
        version="0.1.0",
        title="Correct an uploaded dataset column's PHI classification",
        description=(
            "Re-classifies and re-transforms one column of an already-ingested structured dataset. "
            "Only accepted when the column's current strategy is 'passthrough' (its stored values "
            "are still the real originals) — every other starting strategy already irreversibly "
            "transformed the data at upload time and is rejected with an explanation, not a "
            "best-effort guess. Re-upload the dataset to change those."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin"],
            mutating=True,
            requires_approval=False,
            requires_phi_access=True,
        ),
        tags=["phi", "de-identification", "privacy", "structured-ingestion"],
        owner="hiva-orchestrator",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["compliance_and_audit", "analytics"],
        documentation="docs/platform/adr/ADR-011-phi-deidentification-choke-point.md",
        input_model=CorrectUploadClassificationInput,
        output_model=CorrectUploadClassificationOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = CorrectUploadClassificationInput.model_validate(request.payload)
        started = time.monotonic()

        valid_classifications = {c.value for c in PhiClassification}
        valid_strategies = {s.value for s in TransformStrategy}
        if parsed.new_classification not in valid_classifications:
            raise InvalidCapabilityInput(f"Unknown classification {parsed.new_classification!r}.")
        if parsed.new_transform_strategy not in valid_strategies:
            raise InvalidCapabilityInput(f"Unknown transform_strategy {parsed.new_transform_strategy!r}.")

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
            # another tenant — confirming/denying cross-tenant existence is itself information a
            # caller should not get (same convention as phi_classification.py's connection check).
            if dataset is None or dataset.tenant_id != tenant_uuid:
                raise InvalidCapabilityInput(f"Dataset {parsed.dataset_id!r} does not exist.")

            column = await session.get(StructuredDatasetColumn, (dataset_uuid, parsed.column_name))
            if column is None:
                raise InvalidCapabilityInput(
                    f"Dataset {parsed.dataset_id!r} has no column named {parsed.column_name!r}."
                )

            current_strategy = TransformStrategy(column.transform_strategy)
            if current_strategy is not TransformStrategy.PASSTHROUGH:
                raise InvalidCapabilityInput(
                    f"Column {parsed.column_name!r} was ingested with transform_strategy "
                    f"{current_strategy.value!r}, not 'passthrough' — its original values were "
                    "already irreversibly transformed (generalized/redacted) or pseudonymized at "
                    "upload time and cannot be safely re-derived here. Re-upload the dataset with "
                    "the corrected classification for this column instead."
                )

            previous_classification = column.classification
            previous_strategy = column.transform_strategy
            new_strategy = TransformStrategy(parsed.new_transform_strategy)

            rows = (
                await session.execute(
                    select(StructuredDatasetRow).where(StructuredDatasetRow.dataset_id == dataset_uuid)
                )
            ).scalars().all()

            # PSEUDONYMIZE is resolved as one batch call across every row's value for this column,
            # not per-row — see phi_token_service.py's pseudonymize_batch() docstring: row count
            # alone (not just per-value connection/key-unwrap overhead) made retightening a large
            # column to PSEUDONYMIZE effectively never complete against the remote PHI vault DB.
            if new_strategy is TransformStrategy.PSEUDONYMIZE:
                async with phi_vault_session() as vault_session:
                    cached_keys = await get_or_create_tenant_keys(vault_session, tenant_uuid)
                    try:
                        token_map = await pseudonymize_batch(
                            vault_session,
                            tenant_uuid,
                            f"{dataset_uuid}:{parsed.column_name}",
                            (row.row_data.get(parsed.column_name, "") for row in rows),
                            keys=cached_keys,
                        )
                    finally:
                        cached_keys.zero()
                rows_updated = 0
                for row in rows:
                    raw_value = row.row_data.get(parsed.column_name, "")
                    new_value = token_map.get(raw_value, raw_value)
                    # Reassign (not mutate in place) so SQLAlchemy's JSONB change detection sees a
                    # new object — an in-place `row.row_data[...] = ...` would silently not persist.
                    row.row_data = {**row.row_data, parsed.column_name: new_value}
                    rows_updated += 1
            else:
                rows_updated = 0
                for row in rows:
                    raw_value = row.row_data.get(parsed.column_name, "")
                    new_value = await apply_column_transform(
                        tenant_uuid, dataset_uuid, parsed.column_name, raw_value, new_strategy
                    )
                    row.row_data = {**row.row_data, parsed.column_name: new_value}
                    rows_updated += 1

            column.classification = parsed.new_classification
            column.transform_strategy = parsed.new_transform_strategy
            await session.commit()

        output = CorrectUploadClassificationOutput(
            rows_updated=rows_updated,
            previous_classification=previous_classification,
            previous_transform_strategy=previous_strategy,
        )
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


def build_capabilities() -> list[CorrectUploadClassificationCapability]:
    return [CorrectUploadClassificationCapability()]
