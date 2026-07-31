"""
ClinicalRulePack — the swappable backend for clinical rules (CC/MCC detection, POA validation,
sequencing rules, documentation-gap detection, medical-necessity signals). Mirrors
`hiva_claims_intelligence.rulepacks.RulePack` exactly, by design: both are "rules a customer or a
future increment installs; nothing is pretended without one" — the same discipline applied to a
different domain, not a coincidence.

Discovered via the `hiva.cdi.rulepacks` entry-point group. No pack ships in this package.
"""

import logging
from importlib.metadata import entry_points
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("hiva.cdi.rulepacks")

RULEPACK_ENTRY_POINT_GROUP = "hiva.cdi.rulepacks"


@runtime_checkable
class ClinicalRulePack(Protocol):
    pack_id: str
    version: str
    enables: list[str]
    """Gated feature names this pack makes real, e.g. "cc_mcc_detection", "poa_validation",
    "sequencing", "documentation_gap_detection", "medical_necessity_signals"."""
    terminology: dict[str, str]

    def evaluate(self, clinical_context: dict[str, Any]) -> list[dict[str, Any]]:
        """Evaluate the pack's rules; returns finding dicts, each carrying enough to build an
        `hiva_cdi.evidence.Evidence` (rule_id, terminology_version, confidence, source_spans)."""
        ...


def installed_rulepacks(*, group: str = RULEPACK_ENTRY_POINT_GROUP) -> list[ClinicalRulePack]:
    packs: list[ClinicalRulePack] = []
    for entry_point in entry_points(group=group):
        try:
            loaded = entry_point.load()
            pack = loaded() if isinstance(loaded, type) else loaded
            if not isinstance(pack, ClinicalRulePack):
                raise TypeError(f"{entry_point.value} does not satisfy the ClinicalRulePack protocol")
            packs.append(pack)
        except Exception:
            logger.exception("Failed to load clinical rule pack %r; skipping.", entry_point.name)
    return packs


def enabled_features(packs: list[ClinicalRulePack] | None = None) -> set[str]:
    return {feature for pack in (installed_rulepacks() if packs is None else packs) for feature in pack.enables}
