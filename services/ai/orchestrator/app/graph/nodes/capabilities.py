"""Single source of truth for "which agents actually have a working node in this build."
Planner, Router, and graph/build.py all import this — adding an agent in a later phase means
adding one line here plus the node itself, never touching Planner's or Router's logic.

AgentName.CAPABILITY is `capability_agent_node` — the capability/workflow-registry-aware agent
that subsumes DATA/RESEARCH's job on the happy path (see app/graph/nodes/_capability_selection.py).
DATA/RESEARCH stay implemented too: `planner.py`'s `_fallback_plan()` still produces AgentName.DATA
as the "everything else broke" safety net, independent of the new selection machinery."""

from app.core.graph_state import AgentName

IMPLEMENTED_AGENTS: set[AgentName] = {AgentName.DATA, AgentName.RESEARCH, AgentName.CAPABILITY}
