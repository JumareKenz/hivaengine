"""
Rule packs — the designed gate for the claims features this package refuses to fake.

Coding validation, upcoding, unbundling (NCCI-style edit pairs), modifier validation, medical
necessity and contract compliance all require reference knowledge the platform does not possess
(the HIP claims schema carries no CPT/ICD line coding, no modifiers, no payer contracts — see
PHASE2.md §4). The honest architecture is a plugin point, not a stub: a *rule pack* is an
installed distribution advertising itself under the `hiva.claims.rulepacks` entry-point group,
carrying versioned rules bound to a stated terminology version.

    [project.entry-points."hiva.claims.rulepacks"]
    ncci = "acme_ncci_pack:NcciRulePack"

When a pack that `enables` a gated feature is installed, a later increment of this package
registers the corresponding capability; until then the capability simply does not exist in the
catalogue — a caller can't invoke a pretense. `installed_rulepacks()` is already served through
health/diagnostics so an operator can see exactly which packs (and therefore which gated
features) a deployment actually has.
"""

import logging
from importlib.metadata import entry_points
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("hiva.claims.rulepacks")

RULEPACK_ENTRY_POINT_GROUP = "hiva.claims.rulepacks"


@runtime_checkable
class RulePack(Protocol):
    """The contract a rule pack distribution implements.

    `enables` names the gated capability suffixes the pack makes real (e.g. "coding_validation",
    "unbundling"). `terminology` states the code-system binding its rules assume (e.g.
    {"icd10cm": "2026", "ncci": "2026Q2"}) so every finding can carry the terminology version it
    was evaluated under — the same provenance rule CDI's evidence service enforces.
    """

    pack_id: str
    version: str
    enables: list[str]
    terminology: dict[str, str]

    def evaluate(self, claim_context: dict[str, Any]) -> list[dict[str, Any]]:
        """Evaluate the pack's rules against a loaded claim context; returns finding dicts in
        the same shape as the vetting engine's check results (findings.parse_findings accepts
        them), each carrying `rule_id` in details."""
        ...


def installed_rulepacks(*, group: str = RULEPACK_ENTRY_POINT_GROUP) -> list[RulePack]:
    """Discover installed rule packs. A broken pack is logged and skipped, never fatal —
    matching the fabric's own capability-discovery posture."""
    packs: list[RulePack] = []
    for entry_point in entry_points(group=group):
        try:
            loaded = entry_point.load()
            pack = loaded() if isinstance(loaded, type) else loaded
            if not isinstance(pack, RulePack):
                raise TypeError(f"{entry_point.value} does not satisfy the RulePack protocol")
            packs.append(pack)
        except Exception:
            logger.exception("Failed to load rule pack %r; skipping.", entry_point.name)
    return packs


def enabled_features(packs: list[RulePack] | None = None) -> set[str]:
    """Union of gated feature names the installed packs enable."""
    return {feature for pack in (installed_rulepacks() if packs is None else packs) for feature in pack.enables}
