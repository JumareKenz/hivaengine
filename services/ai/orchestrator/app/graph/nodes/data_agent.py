"""
Wraps admin_chat's NL2SQL pipelines as a tool call rather than reimplementing any query-
generation logic (blueprint 01-current-state-assessment.md principle: "these things are load-
bearing... unify and expose, don't discard and rebuild").

Nothing here branches on health-sector vocabulary. The only domain-specific code in this entire
request path lives inside whichever Connector the Tool Registry resolves to
(tools/connectors/dhis2.py vs. tools/connectors/universal_sql.py) — this node just calls
"query_data" and reports what came back. Body shared with research_agent.py (identical shape,
differs only in AgentName and default connector) — see _shared_query_agent.py.
"""

from app.core.graph_state import AgentName, GraphState
from app.graph.nodes._shared_query_agent import run_query_data_agent


async def data_agent_node(state: GraphState) -> dict:
    return await run_query_data_agent(state, agent=AgentName.DATA, default_connector_type="universal_sql")
