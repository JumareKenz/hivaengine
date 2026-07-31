"""
GrouperService — the isolated, versioned MS-DRG grouper contract Phase 2 explicitly asked for:
"Integrate CMS Grouper through an isolated versioned service. Do NOT implement proprietary DRG
logic. Allow replacement by commercial groupers."

Read literally, that instruction IS this file: a narrow, stable contract a real grouper
implementation (the CMS grouper, or a commercial one — 3M, Optum, etc.) plugs into, with no DRG
assignment logic of any kind living in this platform. `NullGrouperService` is the only
implementation shipped here, and every field on its result says, truthfully, "not grouped."

Discovered via the `hiva.cdi.groupers` entry-point group. Unlike rule packs, at most one grouper
is meaningfully active per tenant at a time (a claim has one DRG, not a set of candidate DRGs
from competing packs) — `resolve_grouper()` picks the first installed one and logs if more than
one is found, rather than silently picking arbitrarily.
"""

import logging
from importlib.metadata import entry_points
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

logger = logging.getLogger("hiva.cdi.grouper")

GROUPER_ENTRY_POINT_GROUP = "hiva.cdi.groupers"


class GrouperResult(BaseModel):
    grouped: bool
    drg_code: str | None = None
    drg_description: str | None = None
    cc_mcc_flags: list[str] = Field(default_factory=list)
    relative_weight: float | None = None
    grouper_name: str
    grouper_version: str


@runtime_checkable
class GrouperService(Protocol):
    grouper_name: str
    grouper_version: str

    async def group(
        self,
        *,
        diagnoses: list[str],
        procedures: list[str],
        demographics: dict[str, Any],
    ) -> GrouperResult: ...


class NullGrouperService:
    grouper_name = "null"
    grouper_version = "none"

    async def group(
        self, *, diagnoses: list[str], procedures: list[str], demographics: dict[str, Any]
    ) -> GrouperResult:
        return GrouperResult(
            grouped=False, grouper_name=self.grouper_name, grouper_version=self.grouper_version
        )


def resolve_grouper(*, group: str = GROUPER_ENTRY_POINT_GROUP) -> GrouperService:
    found: list[GrouperService] = []
    for entry_point in entry_points(group=group):
        try:
            loaded = entry_point.load()
            grouper = loaded() if isinstance(loaded, type) else loaded
            if not isinstance(grouper, GrouperService):
                raise TypeError(f"{entry_point.value} does not satisfy the GrouperService protocol")
            found.append(grouper)
        except Exception:
            logger.exception("Failed to load grouper from entry point %r; skipping.", entry_point.name)

    if not found:
        return NullGrouperService()
    if len(found) > 1:
        logger.warning(
            "Multiple groupers installed (%s); using %r. A tenant should have exactly one "
            "active grouper — installing more than one is a deployment configuration issue.",
            [g.grouper_name for g in found],
            found[0].grouper_name,
        )
    return found[0]
