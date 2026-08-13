"""
The façade every caller outside this package uses: `understand(...)`.

It composes the three tiers in cost order — remember, then reason, then persist — so that a caller
never has to know which of them answered. That matters because the alternative is each call site
re-implementing "check the cache, decide whether it is fresh enough, decide whether to store the
result", and cache policy scattered across call sites is how a system ends up re-deriving the same
semantics on one path and serving stale ones on another.

`understand_named(...)` exists for the query planner, which needs the semantics of whatever metrics
a question plausibly refers to BEFORE a plan is proposed, and must bound how many that is. The bound
is not a token budget — it is a correctness argument: you can only reason about the meaning of
something the question actually refers to, so the candidate set is exactly the fields the question
names, and if it names none there is nothing to interpret before planning.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.semantic import memory, reasoner
from app.core.semantic.interpretation import SemanticInterpretation
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn

logger = logging.getLogger("hiva.core.semantic.service")

MAX_PREPLAN_TARGETS = 3
"""How many metrics may be interpreted before a query plan is proposed. Three covers the questions
that name a metric explicitly or compare two, which is the population this stage exists for. Beyond
that a question is browsing rather than asking, and browsing is served after planning — where
exactly one metric, the one actually selected, needs interpreting."""


async def understand(
    session: AsyncSession,
    dataset: StructuredDataset,
    target: str,
    *,
    target_kind: str = "metric",
    columns: list[StructuredDatasetColumn] | None = None,
    vocabulary: list[str] | None = None,
    entity_column: str | None = None,
    dataset_context: str = "",
    question: str = "",
    reconsider: bool = False,
    router: Any = None,
) -> SemanticInterpretation:
    """What this field means. Served from memory when known, reasoned about when not.

    `reconsider` forces a fresh pass while still passing the stored interpretation in as prior
    context — which is what makes revision a considered disagreement with a specific earlier claim
    rather than an independent re-derivation that happens to differ."""
    stored = await memory.load(session, str(dataset.dataset_id), target)
    if stored is not None and not reconsider:
        return stored

    interpretation = await reasoner.interpret(
        session, dataset, target,
        target_kind=target_kind, columns=columns, vocabulary=vocabulary,
        entity_column=entity_column, dataset_context=dataset_context, question=question,
        prior=stored if reconsider else None,
        router=router,
    )
    await memory.save(session, interpretation)
    return interpretation


async def understand_named(
    session: AsyncSession,
    dataset: StructuredDataset,
    question: str,
    vocabulary: list[str],
    *,
    columns: list[StructuredDatasetColumn] | None = None,
    entity_column: str | None = None,
    dataset_context: str = "",
    limit: int = MAX_PREPLAN_TARGETS,
    router: Any = None,
) -> dict[str, SemanticInterpretation]:
    """Interpret the metrics this question actually names, for use during planning.

    Returns `{}` when the question names nothing — the correct and common case, and the reason this
    stage adds no latency to the majority of questions."""
    named = metrics_named_in(question, vocabulary, limit=limit)
    if not named:
        return {}

    out: dict[str, SemanticInterpretation] = {}
    for target in named:
        out[target] = await understand(
            session, dataset, target,
            columns=columns, vocabulary=vocabulary, entity_column=entity_column,
            dataset_context=dataset_context, question=question, router=router,
        )
    return out


def metrics_named_in(question: str, vocabulary: list[str], *, limit: int = MAX_PREPLAN_TARGETS) -> list[str]:
    """Metric names the question refers to, strongest match first.

    Two acceptance rules, both deliberately strict, because interpreting a metric the question did
    not ask about costs a model call and contributes nothing:

      * the full metric name appears verbatim in the question; or
      * every distinctive word of the metric name appears in the question.

    Partial overlap is rejected outright. `select_relevant_metrics` already does fuzzy ranking for
    the classifier's candidate MENU, where a near-miss is harmless because the model chooses from
    the list. Here a near-miss would be spending real money interpreting the wrong thing."""
    lowered = question.lower()
    scored: list[tuple[int, int, str]] = []
    for name in vocabulary:
        tokens = _distinctive(name)
        if not tokens:
            continue
        if name.lower() in lowered:
            scored.append((0, -len(name), name))
        elif tokens <= _words(lowered):
            scored.append((1, -len(tokens), name))
    scored.sort()
    return [name for _, _, name in scored[:limit]]


_STOPWORDS = frozenset({
    "the", "and", "for", "per", "with", "from", "this", "that", "into", "out", "not",
})


def _distinctive(text: str) -> set[str]:
    import re
    return {
        t for t in re.split(r"[^a-z0-9]+", text.lower())
        if len(t) > 2 and t not in _STOPWORDS
    }


def _words(text: str) -> set[str]:
    import re
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if t}
