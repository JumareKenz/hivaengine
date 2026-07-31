"""Single source of truth for "which agents actually have a working node in this build."
Planner, Router, and graph/build.py all import this — adding an agent in a later phase means
adding one line here plus the node itself, never touching Planner's or Router's logic."""

from app.core.graph_state import AgentName

IMPLEMENTED_AGENTS: set[AgentName] = {AgentName.DATA, AgentName.RESEARCH}
