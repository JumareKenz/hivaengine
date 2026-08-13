"""
Semantic memory — so the system derives a dataset's meaning once instead of once per question.

Two tiers, and the second is why the first is not enough. An in-process LRU serves repeat questions
within a worker; the `dataset_semantic_interpretations` table serves everything else, because this
service runs several uvicorn workers and restarts on deploy, and a purely in-process cache would
make every worker pay the full interpretation cost independently. A dataset's rows are immutable
after ingestion, so there is no invalidation problem to solve: an interpretation of a dataset stays
true for the life of that dataset.

What gets stored is a BELIEF, with its status attached — not a fact. An interpretation the referee
downgraded to `unresolved` is written exactly as it stands, because "we looked at this carefully and
could not settle it" is worth remembering and costs a model call to rediscover. What the status
controls is not whether it is stored but whether anything is allowed to ACT on it:
`SemanticInterpretation.trusted` gates the query planner and the display transform, so an
uncertain reading can be shown to a human and can still never silently steer a computation.
"""

from __future__ import annotations

import logging
from collections import OrderedDict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.semantic.interpretation import SemanticInterpretation
from app.models.semantic_interpretation import DatasetSemanticInterpretation

logger = logging.getLogger("hiva.core.semantic.memory")

_CACHE_MAX_ENTRIES = 512
"""Interpretations are small (a few KB of JSON) and a working analyst returns to the same handful of
metrics repeatedly, so a generous cache is cheap and hits often. Bounded regardless, so a
long-running worker walking a 385-metric vocabulary cannot grow without limit."""

_cache: OrderedDict[tuple[str, str], SemanticInterpretation] = OrderedDict()


def _key(dataset_id: str, target: str) -> tuple[str, str]:
    return (str(dataset_id), target)


def cached(dataset_id: str, target: str) -> SemanticInterpretation | None:
    """The in-process tier alone, without touching the database.

    Exposed separately because the query planner wants to enrich its prompt with whatever semantics
    are ALREADY known and must not pay a database round-trip per candidate metric to find out that
    the answer is "nothing yet"."""
    found = _cache.get(_key(dataset_id, target))
    if found is not None:
        _cache.move_to_end(_key(dataset_id, target))
    return found


def remember_locally(interpretation: SemanticInterpretation) -> None:
    key = _key(interpretation.dataset_id, interpretation.target)
    _cache[key] = interpretation
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_MAX_ENTRIES:
        _cache.popitem(last=False)


async def load(
    session: AsyncSession, dataset_id: str, target: str
) -> SemanticInterpretation | None:
    """The newest stored interpretation of this target, from either tier.

    Never raises: semantic memory is an optimization plus an audit trail, and a database hiccup
    here must cost a re-derivation, never a user's answer."""
    local = cached(dataset_id, target)
    if local is not None:
        return local
    try:
        row = (await session.execute(
            select(DatasetSemanticInterpretation)
            .where(
                DatasetSemanticInterpretation.dataset_id == dataset_id,
                DatasetSemanticInterpretation.target == target,
            )
            .order_by(DatasetSemanticInterpretation.version.desc())
            .limit(1)
        )).scalars().first()
    except Exception as exc:  # noqa: BLE001 — see docstring
        logger.warning("Semantic memory read failed for %r: %r", target, exc)
        return None
    if row is None:
        return None

    interpretation = SemanticInterpretation.from_payload(str(row.dataset_id), row.payload)
    remember_locally(interpretation)
    return interpretation


async def load_all(
    session: AsyncSession, dataset_id: str
) -> dict[str, SemanticInterpretation]:
    """Every target's newest interpretation for one dataset, in a single query.

    Used to enrich the query planner's prompt: whatever this dataset's semantics are already known
    to be should inform the plan, and doing that one metric at a time would be a round-trip per
    candidate on a path that runs for every question."""
    try:
        newest = (
            select(
                DatasetSemanticInterpretation.target,
                func.max(DatasetSemanticInterpretation.version).label("version"),
            )
            .where(DatasetSemanticInterpretation.dataset_id == dataset_id)
            .group_by(DatasetSemanticInterpretation.target)
            .subquery()
        )
        rows = (await session.execute(
            select(DatasetSemanticInterpretation).join(
                newest,
                (DatasetSemanticInterpretation.target == newest.c.target)
                & (DatasetSemanticInterpretation.version == newest.c.version),
            ).where(DatasetSemanticInterpretation.dataset_id == dataset_id)
        )).scalars().all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Semantic memory bulk read failed for dataset %s: %r", dataset_id, exc)
        return {}

    out: dict[str, SemanticInterpretation] = {}
    for row in rows:
        interpretation = SemanticInterpretation.from_payload(str(row.dataset_id), row.payload)
        out[row.target] = interpretation
        remember_locally(interpretation)
    return out


async def save(session: AsyncSession, interpretation: SemanticInterpretation) -> None:
    """Append this interpretation as a new version. Never overwrites, never raises.

    An interpretation with no reading at all is cached but not persisted — that is the shape
    produced when the model was unavailable or its output was unusable, which is a fact about the
    infrastructure rather than about the data, and writing it would poison the next request into
    reusing a failure."""
    remember_locally(interpretation)
    if not interpretation.reading.label:
        return

    try:
        current = (await session.execute(
            select(func.max(DatasetSemanticInterpretation.version)).where(
                DatasetSemanticInterpretation.dataset_id == interpretation.dataset_id,
                DatasetSemanticInterpretation.target == interpretation.target,
            )
        )).scalar()
        version = int(current or 0) + 1
        session.add(DatasetSemanticInterpretation(
            dataset_id=interpretation.dataset_id,
            target=interpretation.target,
            version=version,
            target_kind=interpretation.target_kind,
            status=interpretation.status.value,
            confidence=interpretation.reading.confidence,
            payload={**interpretation.to_payload(), "version": version},
        ))
        await session.commit()
        logger.info(
            "Stored semantic interpretation v%d of %r [%s]",
            version, interpretation.target, interpretation.status.value,
        )
    except Exception as exc:  # noqa: BLE001 — see docstring
        logger.warning("Semantic memory write failed for %r: %r", interpretation.target, exc)
        await session.rollback()


def clear_cache() -> None:
    """For tests, and for any path that re-ingests a dataset in place."""
    _cache.clear()
