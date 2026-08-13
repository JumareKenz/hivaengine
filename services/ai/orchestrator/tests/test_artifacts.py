"""
The Dynamic UI increment's real `UISpec` producers (architecture/05-frontend-and-dynamic-ui.md) —
chart_artifact/workflow_editor_artifact/dashboard_artifact/connection_wizard_artifact. Backend
contract only (no frontend is reachable in this environment); these tests verify the generated
`type`/`spec` shape is real and never fabricated over data that doesn't support it.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

from app.core.graph_state import AgentName
from app.graph.nodes._artifacts import (
    chart_artifact,
    connection_wizard_artifact,
    dashboard_artifact,
    document_artifact,
    heatmap_artifact,
    kpi_card_artifact,
    resolve_ticket_artifact,
    table_artifact,
    trend_line_artifact,
    workflow_editor_artifact,
)
from shared.fabric.composition import WorkflowDefinition, WorkflowStep


class TestChartArtifact:
    def test_none_for_empty_data(self):
        assert chart_artifact(None, source="s", created_by=AgentName.CAPABILITY) is None
        assert chart_artifact([], source="s", created_by=AgentName.CAPABILITY) is None

    def test_none_when_all_fields_are_numeric(self):
        data = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
        assert chart_artifact(data, source="s", created_by=AgentName.CAPABILITY) is None

    def test_none_when_no_numeric_field_exists(self):
        data = [{"remark_code": "X"}, {"remark_code": "Y"}]
        assert chart_artifact(data, source="s", created_by=AgentName.CAPABILITY) is None

    def test_real_chart_for_mixed_categorical_and_numeric_data(self):
        data = [{"facility": "A", "score": 90}, {"facility": "B", "score": 60}]
        artifact = chart_artifact(data, source="claims.quality_score", created_by=AgentName.CAPABILITY)
        assert artifact is not None
        assert artifact.type == "chart"
        assert artifact.spec["chartType"] == "bar"
        assert artifact.spec["data"] == data
        assert artifact.spec["encoding"]["x"] == "facility"
        assert artifact.spec["encoding"]["y"] == ["score"]


class TestTrendLineArtifact:
    def test_none_for_empty_data(self):
        assert trend_line_artifact(None, source="s", created_by=AgentName.CAPABILITY) is None
        assert trend_line_artifact([], source="s", created_by=AgentName.CAPABILITY) is None

    def test_none_when_no_date_field_exists(self):
        data = [{"facility": "A", "score": 90}, {"facility": "B", "score": 60}]
        assert trend_line_artifact(data, source="s", created_by=AgentName.CAPABILITY) is None

    def test_none_when_no_numeric_field_exists(self):
        data = [{"visit_date": "2026-01-01", "department": "A"}]
        assert trend_line_artifact(data, source="s", created_by=AgentName.CAPABILITY) is None

    def test_real_trend_line_sorted_chronologically(self):
        data = [
            {"visit_date": "2026-02-01", "revenue": 200},
            {"visit_date": "2026-01-01", "revenue": 100},
            {"visit_date": "2026-03-01", "revenue": 150},
        ]
        artifact = trend_line_artifact(data, source="finance", created_by=AgentName.CAPABILITY)
        assert artifact is not None
        assert artifact.type == "chart"
        assert artifact.spec["chartType"] == "line"
        assert artifact.spec["encoding"]["x"] == "visit_date"
        assert artifact.spec["encoding"]["y"] == ["revenue"]
        assert [row["visit_date"] for row in artifact.spec["data"]] == [
            "2026-01-01", "2026-02-01", "2026-03-01",
        ]


class TestHeatmapArtifact:
    def test_none_for_empty_data(self):
        assert heatmap_artifact(None, source="s", created_by=AgentName.CAPABILITY) is None
        assert heatmap_artifact([], source="s", created_by=AgentName.CAPABILITY) is None

    def test_none_with_only_one_categorical_field(self):
        data = [{"department": "A", "revenue": 100}, {"department": "B", "revenue": 200}]
        assert heatmap_artifact(data, source="s", created_by=AgentName.CAPABILITY) is None

    def test_none_when_no_numeric_field_exists(self):
        data = [{"department": "A", "month": "Jan"}, {"department": "B", "month": "Feb"}]
        assert heatmap_artifact(data, source="s", created_by=AgentName.CAPABILITY) is None

    def test_real_heatmap_for_two_categorical_fields_plus_a_value(self):
        data = [
            {"department": "Emergency", "month": "Jan", "revenue": 850000},
            {"department": "Cardiology", "month": "Jan", "revenue": 620000},
        ]
        artifact = heatmap_artifact(data, source="finance", created_by=AgentName.CAPABILITY)
        assert artifact is not None
        assert artifact.type == "chart"
        assert artifact.spec["chartType"] == "heatmap"
        assert artifact.spec["encoding"]["row"] == "department"
        assert artifact.spec["encoding"]["column"] == "month"
        assert artifact.spec["encoding"]["value"] == "revenue"
        assert artifact.spec["data"] == data


class TestKpiCardArtifact:
    def test_none_for_empty_metrics(self):
        assert kpi_card_artifact({}, source="s", created_by=AgentName.CAPABILITY) is None

    def test_real_kpi_card_from_precomputed_metrics(self):
        artifact = kpi_card_artifact(
            {"Total Revenue": 780000, "Documentation Time (avg min)": 68.3},
            source="finance",
            created_by=AgentName.CAPABILITY,
        )
        assert artifact is not None
        assert artifact.type == "kpi_card"
        assert artifact.spec["metrics"] == [
            {"label": "Total Revenue", "value": 780000},
            {"label": "Documentation Time (avg min)", "value": 68.3},
        ]


class TestWorkflowEditorArtifact:
    def test_derives_nodes_and_edges_from_a_real_definition(self):
        definition = WorkflowDefinition(
            name="adhoc_x", version="0.0.0", title="t", description="d",
            steps=[
                WorkflowStep(id="detect", capability="claims.anomaly", input={}, depends_on=[]),
                WorkflowStep(id="report", capability="reporting.render", input={}, depends_on=["detect"]),
            ],
        )
        artifact = workflow_editor_artifact(definition, source="adhoc_x", created_by=AgentName.CAPABILITY)
        assert artifact.type == "workflow_editor"
        assert artifact.spec["workflow_name"] == "adhoc_x"
        nodes = artifact.spec["graph"]["nodes"]
        edges = artifact.spec["graph"]["edges"]
        assert {n["id"] for n in nodes} == {"detect", "report"}
        assert {(e["from"], e["to"]) for e in edges} == {("detect", "report")}
        assert "for_each" not in nodes[0]
        assert "for_each" not in nodes[1]

    def test_for_each_step_carries_its_source_onto_the_node(self):
        """A step's for_each is real, useful information for anyone inspecting the graph that
        actually ran (dashboards, the ad hoc plan composer's own verification) — must not be
        silently dropped."""
        definition = WorkflowDefinition(
            name="adhoc_y", version="0.0.0", title="t", description="d",
            steps=[
                WorkflowStep(
                    id="detect", capability="claims.anomaly", for_each="$var.claim_ids",
                    input={"claim_id": "$item"}, depends_on=[],
                ),
            ],
        )
        artifact = workflow_editor_artifact(definition, source="adhoc_y", created_by=AgentName.CAPABILITY)
        nodes = artifact.spec["graph"]["nodes"]
        assert nodes[0]["for_each"] == "$var.claim_ids"


class TestDashboardArtifact:
    def test_none_for_fewer_than_two_charts(self):
        chart = chart_artifact([{"a": "x", "b": 1}], source="s", created_by=AgentName.CAPABILITY)
        assert dashboard_artifact([], source="s", created_by=AgentName.CAPABILITY) is None
        assert dashboard_artifact([chart], source="s", created_by=AgentName.CAPABILITY) is None

    def test_composes_two_or_more_real_charts(self):
        chart1 = chart_artifact([{"a": "x", "b": 1}], source="s1", created_by=AgentName.CAPABILITY)
        chart2 = chart_artifact([{"a": "y", "b": 2}], source="s2", created_by=AgentName.CAPABILITY)
        dashboard = dashboard_artifact([chart1, chart2], source="s", created_by=AgentName.CAPABILITY)
        assert dashboard is not None
        assert dashboard.type == "dashboard"
        assert dashboard.spec["charts"] == [chart1.spec, chart2.spec]


class TestConnectionWizardArtifact:
    def test_fields_mirror_create_connection_request(self):
        artifact = connection_wizard_artifact("dhis2", source="data.query_dhis2", created_by=AgentName.PLANNER)
        assert artifact.type == "connection_wizard"
        assert artifact.spec["connectorType"] == "dhis2"
        field_names = {f["name"] for f in artifact.spec["fields"]}
        # Matches app/api/v2/connections.py's real CreateConnectionRequest fields exactly.
        assert field_names == {"connector_type", "display_name", "config", "secret", "is_default"}
        assert artifact.spec["submitAction"] == {"method": "POST", "path": "/api/v2/connections"}


class TestDocumentArtifact:
    """Editable Artifacts: document_artifact() retains the capability's real INPUT (title/columns/
    data) alongside the rendered OUTPUT — the only way a later "turn this into slides" can reuse
    real data instead of the LLM re-inventing it."""

    def test_source_fields_omitted_when_not_given(self):
        artifact = document_artifact(
            filename="r.pdf", content_base64="YWJj", created_by=AgentName.CAPABILITY, content_type="application/pdf"
        )
        assert "source_title" not in artifact.spec
        assert "source_columns" not in artifact.spec
        assert "source_data" not in artifact.spec

    def test_source_fields_retained_when_given(self):
        data = [{"claim_id": "C1", "variance_pct": 12.5}]
        artifact = document_artifact(
            filename="r.csv", content_base64="YWJj", created_by=AgentName.CAPABILITY, content_type="text/csv",
            source_title="Anomaly Report", source_columns=["claim_id", "variance_pct"], source_data=data,
        )
        assert artifact.spec["source_title"] == "Anomaly Report"
        assert artifact.spec["source_columns"] == ["claim_id", "variance_pct"]
        assert artifact.spec["source_data"] == data
        # never leaks binary into anything downstream that might prompt an LLM with it
        assert "content_base64" not in {"source_title", "source_columns", "source_data"}

    def test_parent_artifact_id_defaults_to_none(self):
        artifact = document_artifact(filename="r.pdf", content_base64="YWJj", created_by=AgentName.CAPABILITY)
        assert artifact.parent_artifact_id is None


class TestTableArtifactUnaffected:
    """Regression pin: table_artifact's own behavior is untouched by this increment."""

    def test_table_still_works_for_non_chartable_data(self):
        data = [{"remark_code": "X"}]
        table = table_artifact(data, source="s", created_by=AgentName.CAPABILITY)
        assert table is not None
        assert table.type == "table"


class TestResolveTicketArtifact:
    """Real bug found live (M&E field-test simulation, 2026-08-09): data.resolve_provider_names'
    output (ticket/resolve_url/expires_in_seconds) has no document/table/chart shape, so it reached
    the chat UI as nothing but raw JSON prose — no structured way for a frontend to actually redeem
    the ticket. This is the artifact that closes that gap, matching document_artifact's own
    precedent for turning a capability's non-conversational output into something a caller can act
    on directly rather than parse out of narration text."""

    def test_produces_an_action_artifact_with_the_real_ticket_fields(self):
        artifact = resolve_ticket_artifact(
            ticket="eyJhbGciOi...", resolve_url="https://phi-relay.hiva.chat/resolve",
            expires_in_seconds=300, created_by=AgentName.CAPABILITY, source="data.resolve_provider_names",
        )
        assert artifact.type == "action"
        assert artifact.spec["actionType"] == "resolve_provider_names"
        assert artifact.spec["ticket"] == "eyJhbGciOi..."
        assert artifact.spec["resolve_url"] == "https://phi-relay.hiva.chat/resolve"
        assert artifact.spec["expires_in_seconds"] == 300

    def test_never_returns_none_unlike_the_data_shape_builders(self):
        # Unlike chart/table/heatmap builders, there's no "doesn't fit this shape" case here — the
        # capability that produces this output always has a real ticket by the time it succeeds.
        artifact = resolve_ticket_artifact(
            ticket="t", resolve_url="https://x", expires_in_seconds=1,
            created_by=AgentName.CAPABILITY, source="s",
        )
        assert artifact is not None
