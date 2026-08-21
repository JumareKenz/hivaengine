"""HIU cost table — how many HIU one gated call costs, per product surface.

PLACEHOLDER VALUES. Nothing in this codebase defines what a HIU is worth or how products
should be weighted relative to each other — these numbers are a starting default (documents/
chatbots/dhis2/hivalink calls cost 1, vetting costs more since it does more work per call: an
LLM-backed recommendation plus multiple deterministic checks against a live claims DB) so the
ledger has *something* to enforce from day one, not a pricing decision. Confirm real weights
with whoever owns pricing before these numbers are load-bearing for actual invoices.

Keyed by the same scope strings already established as the API-key scoping vocabulary:
  chatbot_platform: "chatbots", "documents", "vetting"
    (app/models/organization.py::API_KEY_SCOPES)
  admin_chat: "hivalink", "dhis2"
    (app/repositories/org_api_key_repo.py::API_KEY_SCOPES)
"""

HIU_COSTS: dict[str, int] = {
    "chatbots": 1,
    "documents": 1,
    "vetting": 5,
    "hivalink": 2,
    "dhis2": 2,
}

DEFAULT_COST = 1
"""Applied to any scope not listed above, so a new product surface added later still gets
metered (at the conservative default) instead of silently metering nothing until someone
remembers to add it here."""


def cost_for(scope: str) -> int:
    return HIU_COSTS.get(scope, DEFAULT_COST)
