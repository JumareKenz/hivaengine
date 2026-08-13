"""
Applies one `TransformStrategy` to one raw value for a structured-ingestion column. Shared by
`app/api/v2/data_uploads.py` (the original ingest) and `app/fabric/structured_dataset_correction.py`
(re-transforming an already-ingested column under a corrected classification) so the two paths can
never drift on what e.g. PSEUDONYMIZE actually does.

Split out of data_uploads.py specifically so app/fabric/ (which may depend on app/core/, never the
reverse — ADR-011) can use it without importing the API layer.
"""

import uuid

from app.core.phi_taxonomy import TransformStrategy
from app.core.phi_token_service import pseudonymize
from app.core.phi_transforms import generalize_age, generalize_dob, generalize_geography, redact_free_text
from app.core.phi_vault_database import phi_vault_session


async def apply_column_transform(
    tenant_id: uuid.UUID, dataset_id: uuid.UUID, column_name: str, value: str, strategy: TransformStrategy
) -> str:
    """Single-VALUE transform — correct for one cell, but PSEUDONYMIZE here still costs
    `pseudonymize()`'s 1-to-4 round trips to the PHI vault database on its own fresh session. Both
    real callers (`app/api/v2/data_uploads.py`, `app/fabric/structured_dataset_correction.py`)
    resolve an entire PSEUDONYMIZE column's values in one `phi_token_service.pseudonymize_batch()`
    call BEFORE their row loop reaches here — this function is only ever handed non-PSEUDONYMIZE
    strategies by either of them today. Kept correct and independently callable (not deleted) as
    the honest single-cell primitive `pseudonymize_batch()` is built on top of, and in case a
    future caller genuinely only has one value to transform — just don't loop this over many rows
    for PSEUDONYMIZE, or the exact scaling problem `pseudonymize_batch()` exists to avoid comes
    right back.

    Does NOT take a caller-supplied session for the PSEUDONYMIZE path — `pseudonymize()` commits
    the session it's given (its own dedup-insert lifecycle); sharing the caller's own main-DB
    session here would prematurely commit whatever multi-row transaction the caller is still in the
    middle of. A fresh, isolated session per call keeps transactions independent, exactly like
    `PhiRedactingConnector.query()` does for the same reason.
    """
    if not value:
        return value
    if strategy is TransformStrategy.PASSTHROUGH:
        return value
    if strategy is TransformStrategy.PSEUDONYMIZE:
        async with phi_vault_session() as token_session:
            return await pseudonymize(token_session, tenant_id, f"{dataset_id}:{column_name}", value)
    if strategy is TransformStrategy.GENERALIZE_DATE:
        return generalize_dob(value) or value
    if strategy is TransformStrategy.GENERALIZE_AGE:
        return generalize_age(value) or value
    if strategy is TransformStrategy.GENERALIZE_GEOGRAPHY:
        return generalize_geography(value) or value
    if strategy is TransformStrategy.REDACT:
        return redact_free_text(value)
    return value  # pragma: no cover — exhaustive over TransformStrategy's members
