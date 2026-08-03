"""
One shared way to build a `CapabilityContext` from `GraphState` — used by both `planner.py`
(to build the role-filtered catalogue before routing exists) and `capability_agent.py` (to
actually invoke), so the two never construct a context two different ways and drift.

Mirrors `app/api/v2/capabilities.py::to_context()` for a graph node instead of an HTTP request:
everything it reads (tenant/user/roles/bearer_token) already lives in `GraphState`; a graph node
has no `Request` object, so `connection_id` is read directly off `turn_input.connection_id_hint`
(the same hint `router.py` itself reads for the data/research path) rather than from
`routing_decision.params`, which is still `None` at planning time — the planner needs a context
too, to build the catalogue, before the router has run.

`tenant_id` comes from `state["user"].tenant_id` — the *external* chatbot_platform org id off the
verified JWT, matching `to_context()`'s own convention exactly — and NOT `state["tenant_id"]`,
which `conversations.py`'s `send_message` has already resolved to the *internal* tenant UUID for
its own repository calls. Every adapter downstream of `CapabilityContext` (`PostgresAuditSink`,
`ConnectionSecretResolver`, ...) re-resolves the external id itself via
`get_or_create_by_chatbot_platform_org_id`; handing it the already-internal UUID instead makes it
resolve (or silently create) a second, wrong tenant row with none of the real org's connections —
found by running this end-to-end against a real Claimify-backed capability, not by inspection.
"""

from app.core.graph_state import GraphState
from shared.fabric.contracts import CapabilityContext


def capability_context_from_state(state: GraphState) -> CapabilityContext:
    return CapabilityContext(
        tenant_id=state["user"].tenant_id,
        user_id=state["user"].user_id,
        roles=state["user"].roles,
        bearer_token=state["user"].bearer_token,
        connection_id=state["turn_input"].connection_id_hint,
        attributes={"conversation_id": state["conversation_id"]},
    )
