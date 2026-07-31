"""
Answers questions against the tenant's connected documents/knowledge corpus (chatbot_platform's
RAG engine, via tools/connectors/documents.py) — the counterpart to data_agent.py for
unstructured sources. Same tool ("query_data"), same shared execution body
(_shared_query_agent.py); only the AgentName and default connector_type differ.
"""

from app.core.graph_state import AgentName, GraphState
from app.graph.nodes._shared_query_agent import run_query_data_agent


async def research_agent_node(state: GraphState) -> dict:
    return await run_query_data_agent(state, agent=AgentName.RESEARCH, default_connector_type="documents")
