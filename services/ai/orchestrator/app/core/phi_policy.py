"""
Per-connection PHI enforcement policy (ADR-011) — loads confirmed `phi_column_classifications`
rows and resolves them into a single `column_name -> (classification, strategy)` map that
`PhiRedactingConnector` applies to a query result.

**Why keyed by column name alone, not (entity_name, column_name):** a `ConnectorQueryResult.data`
row is whatever the tenant's live NL2SQL/DHIS2/FHIR query returned — for `universal_sql`
specifically, a multi-table JOIN's result carries no per-column table provenance at all (confirmed
directly in `admin_chat`'s query pipeline: results are plain `list[dict]`, column name only). This
capability genuinely cannot know which *entity* a returned column came from, so per-entity
classification (which IS what's stored, since a `name` column might mean something different in
`patients` vs `staff`) is merged down to one policy per column name **per connection**, taking the
most protective classification found across every entity that column name appears in. If `name` is
`direct_identifier` in one table and `non_identifying` in another, every `name` column returned by
this connection is treated as `direct_identifier` — over-protective rather than under-protective,
which is the correct direction for a fail-closed system when true provenance is unavailable.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phi_taxonomy import PhiClassification, TransformStrategy, suggest_column_policy
from app.models.phi_classification import PhiColumnClassification
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn

_SEVERITY: dict[PhiClassification, int] = {
    PhiClassification.NON_IDENTIFYING: 0,
    PhiClassification.QUASI_IDENTIFIER: 1,
    PhiClassification.FREE_TEXT: 2,
    PhiClassification.DIRECT_IDENTIFIER: 3,
    PhiClassification.PROVIDER_IDENTIFIER: 3,
    PhiClassification.UNCLASSIFIED: 4,
}
"""Ordering used to resolve a column name mapping to different classifications across entities —
higher wins. `direct_identifier` and `provider_identifier` are deliberately tied at the most severe
confirmed-classification tier: reversible pseudonymization is a safe default even for a column that
turns out to be non-identifying in some other table, while the reverse (treating a real identifier
— of a patient OR a provider — as non-identifying) is the actual harm this exists to prevent.
`unclassified` outranks both: it is not a real classification of the data at all, only "nothing
recognized this," so if a column resolves to `unclassified` in one entity and something concrete in
another, the concrete one carries more information and should still lose to caution here — treating
the merge as "at least one entity gave us no positive signal" is the fail-closed choice."""


@dataclass(frozen=True)
class ColumnPolicy:
    classification: PhiClassification
    transform_strategy: TransformStrategy
    confirmed: bool
    """False when this policy came from the heuristic fallback (`suggest_column_policy`), not a
    human-confirmed row — carried through so callers/tests can distinguish "actually reviewed" from
    "best guess," even though both are enforced identically today."""


async def load_connection_policy(
    session: AsyncSession, tenant_id: uuid.UUID, connection_id: uuid.UUID
) -> dict[str, ColumnPolicy]:
    """Every CURRENT (unsuperseded) confirmed classification for this connection, merged to one
    entry per column name via `_SEVERITY`. Does not include heuristic-only columns — those are
    resolved lazily per-column by `resolve_column_policy` below, so a schema this policy has never
    seen a name for still gets a real answer instead of a KeyError.
    """
    rows = (
        await session.execute(
            select(PhiColumnClassification).where(
                PhiColumnClassification.tenant_id == tenant_id,
                PhiColumnClassification.connection_id == connection_id,
                PhiColumnClassification.superseded_at.is_(None),
            )
        )
    ).scalars().all()

    policy: dict[str, ColumnPolicy] = {}
    for row in rows:
        classification = PhiClassification(row.classification)
        candidate = ColumnPolicy(
            classification=classification,
            transform_strategy=TransformStrategy(row.transform_strategy),
            confirmed=True,
        )
        existing = policy.get(row.column_name)
        if existing is None or _SEVERITY[classification] > _SEVERITY[existing.classification]:
            policy[row.column_name] = candidate

    return policy


async def load_dataset_column_policy(
    session: AsyncSession, tenant_id: uuid.UUID, dataset_id: uuid.UUID
) -> dict[str, ColumnPolicy]:
    """`TabularConnector`'s counterpart to `load_connection_policy` — an uploaded dataset's columns
    are classified once, at upload time, into `structured_dataset_columns` (one row per column, no
    entity ambiguity, no `_SEVERITY` merge needed: `apply_column_transform` already used exactly
    this classification to produce the very data being re-checked here). Every column returned is
    `confirmed=True` — not because a human reviewed it, but because it is the SAME classification
    that produced `row_data`, so treating it as authoritative is correct, not optimistic.

    Tenant-verified: a `dataset_id` that doesn't exist, or belongs to a different tenant, resolves
    to `{}` rather than raising — `resolve_column_policy` then falls back to the name-heuristic for
    every column, the same fail-closed posture `load_connection_policy`'s callers already rely on
    for an unrecognized connection.

    Fail-closed by omission, not by row: a `row_data` key with no matching `StructuredDatasetColumn`
    (which should not happen — see `data_uploads.py`'s write-time invariant — but this function
    makes no assumption that it can't) is simply absent from the returned dict, so
    `resolve_column_policy` falls through to the heuristic for that one column rather than the
    whole dataset.
    """
    dataset = await session.get(StructuredDataset, dataset_id)
    if dataset is None or dataset.tenant_id != tenant_id:
        return {}

    columns = (
        await session.execute(
            select(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id == dataset_id)
        )
    ).scalars().all()

    return {
        column.column_name: ColumnPolicy(
            classification=PhiClassification(column.classification),
            transform_strategy=TransformStrategy(column.transform_strategy),
            confirmed=True,
        )
        for column in columns
    }


def resolve_column_policy(column_name: str, confirmed_policy: dict[str, ColumnPolicy]) -> ColumnPolicy:
    """The single resolution point `PhiRedactingConnector` calls per column: a confirmed policy
    wins outright; anything else falls back to the same name-heuristic
    `data.suggest_phi_classification` uses (ADR-011's stated, honest scope — see
    `app/fabric/phi_classification.py`'s module docstring for the residual gap this leaves)."""
    existing = confirmed_policy.get(column_name)
    if existing is not None:
        return existing

    classification, strategy = suggest_column_policy(column_name)
    return ColumnPolicy(classification=classification, transform_strategy=strategy, confirmed=False)
