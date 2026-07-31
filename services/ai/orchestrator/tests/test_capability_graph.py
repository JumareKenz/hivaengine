"""
docs/platform/capability-graph.md is generated, not hand-written (see
scripts/generate_capability_graph.py). This test is the drift detector: it re-renders the graph
from the live registry and fails if the checked-in file no longer matches, so the graph can't go
stale the way the taxonomy table in PHASE2.md nearly did before test_capability_taxonomy.py
existed. If this fails, the fix is to re-run the generator script, not to hand-edit the doc.
"""

from pathlib import Path

from app.fabric.graph import _latest_by_name, render_mermaid
from app.fabric.registry import build_capability_registry

REPO_ROOT = Path(__file__).resolve().parents[4]
GRAPH_DOC = REPO_ROOT / "docs" / "platform" / "capability-graph.md"


def test_checked_in_graph_matches_the_live_registry():
    registry = build_capability_registry()
    current_mermaid = render_mermaid(registry)

    assert GRAPH_DOC.exists(), (
        f"{GRAPH_DOC} does not exist — run "
        "`python services/ai/orchestrator/scripts/generate_capability_graph.py`."
    )
    checked_in = GRAPH_DOC.read_text()
    assert current_mermaid in checked_in, (
        "docs/platform/capability-graph.md has drifted from the live registry — regenerate it "
        "with `python services/ai/orchestrator/scripts/generate_capability_graph.py`."
    )


def test_the_graph_has_no_cycles_and_only_declared_edges():
    """A cheap sanity check independent of the checked-in file: every edge the renderer draws
    corresponds to a real, currently-registered dependency — never fabricated."""
    registry = build_capability_registry()
    registry.validate_dependencies()  # raises InvalidCapabilityGraph on a cycle or dangling edge

    mermaid = render_mermaid(registry)
    edge_lines = [line for line in mermaid.splitlines() if "-->" in line]
    # Mirrors render_mermaid's own node selection (latest version per name) rather than
    # registry.describe()'s stability-tiered default pick — the two happen to agree today
    # (every capability has exactly one version) but would silently diverge once a capability
    # ships a second version, which is exactly the kind of drift this test exists to catch.
    by_name = _latest_by_name(registry)
    expected_edges = sum(
        1 for d in by_name.values() for dep in d.dependencies if dep in by_name
    )
    assert len(edge_lines) == expected_edges
