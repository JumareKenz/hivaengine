"""Reading and writing the named-result namespace backed by `dataset_session_variables`.

Kept separate from `dataset_sandbox` so the security boundary stays one file: this module decides
what a name *refers to*, `dataset_sandbox.validate` decides whether the SQL behind it may run, and
a stored definition goes through that same validation on every use. A variable saved yesterday
under yesterday's rules is re-checked against today's.
"""

from __future__ import annotations

import logging
import re
import uuid

from sqlalchemy import delete, select

from app.core.dataset_sandbox import SCOPE_RELATION, SandboxRejection, validate
from app.models.dataset_session import DatasetSessionVariable

logger = logging.getLogger("hiva.core.dataset_session")

MAX_VARIABLES = 12
"""Per session, per dataset. Every live variable becomes a CTE on every subsequent query, so an
unbounded namespace would grow the statement — and its planning cost — without limit."""

VALID_NAME = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
"""Lowercase identifier, no quoting needed, and — critically — it must not be able to collide with
the scope relation or shadow a real column."""


def usable_name(name: str, reserved: set[str]) -> str | None:
    lowered = (name or "").strip().lower()
    if not VALID_NAME.match(lowered):
        return None
    if lowered == SCOPE_RELATION or lowered in {r.lower() for r in reserved}:
        return None
    return lowered


async def load(session, session_key: str, dataset_id: uuid.UUID) -> list[DatasetSessionVariable]:
    rows = (await session.execute(
        select(DatasetSessionVariable)
        .where(
            DatasetSessionVariable.session_key == session_key,
            DatasetSessionVariable.dataset_id == dataset_id,
        )
        .order_by(DatasetSessionVariable.created_at)
    )).scalars().all()
    return list(rows)


async def save(session, *, session_key, tenant_id, dataset_id, name, sql, description=""):
    """Upsert by name. Redefining a name is how a namespace normally behaves, so this replaces
    rather than versioning — and the previous definition was never the source of truth for any
    stored numbers, only for how to recompute them."""
    await session.execute(
        delete(DatasetSessionVariable).where(
            DatasetSessionVariable.session_key == session_key,
            DatasetSessionVariable.dataset_id == dataset_id,
            DatasetSessionVariable.name == name,
        )
    )
    session.add(DatasetSessionVariable(
        session_key=session_key, tenant_id=uuid.UUID(str(tenant_id)), dataset_id=dataset_id,
        name=name, sql=sql, description=description or "",
    ))
    await session.commit()


async def forget(session, session_key: str, dataset_id: uuid.UUID, name: str | None = None) -> int:
    statement = delete(DatasetSessionVariable).where(
        DatasetSessionVariable.session_key == session_key,
        DatasetSessionVariable.dataset_id == dataset_id,
    )
    if name:
        statement = statement.where(DatasetSessionVariable.name == name)
    result = await session.execute(statement)
    await session.commit()
    return result.rowcount or 0


def as_ctes(variables: list[DatasetSessionVariable]) -> str:
    """The stored definitions, re-validated, as CTE clauses to append after the scope CTE.

    A definition that no longer validates is DROPPED rather than raising: the rules that reject it
    were tightened for a reason, and one bad saved variable must not make every later question on
    that dataset unanswerable."""
    clauses = []
    for variable in variables:
        try:
            statement = validate(variable.sql)
        except SandboxRejection as rejection:
            logger.warning(
                "Dropping session variable %r — it no longer validates: %s", variable.name, rejection
            )
            continue
        clauses.append(f"{variable.name} AS ({statement})")
    return ", ".join(clauses)


def describe(variables: list[DatasetSessionVariable]) -> str:
    if not variables:
        return ""
    lines = [
        f"  {v.name}" + (f" — {v.description}" if v.description else "")
        for v in variables
    ]
    return (
        "Results you saved earlier are available as tables alongside `data`, already computed:\n"
        + "\n".join(lines)
    )
