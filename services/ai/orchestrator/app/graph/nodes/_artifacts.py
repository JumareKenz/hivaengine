"""
Artifact builders shared across graph nodes. `table_artifact` was originally private to
`_shared_query_agent.py`; generalized here (plain `data`/`source` arguments instead of the
connector-specific `QueryDataOutput` wrapper) so `capability_agent.py` can build the same
`ArtifactRef` shape from a `CapabilityResult`/`WorkflowResult`'s raw output dict, which has no
`QueryDataOutput` wrapper at all.

`chart_artifact`/`workflow_editor_artifact`/`dashboard_artifact`/`connection_wizard_artifact` are
the Dynamic UI increment's real `UISpec` producers (architecture/05-frontend-and-dynamic-ui.md's
typed union — `type`/`spec` here match that schema exactly). Backend contract only: no frontend is
reachable in this environment to render these (confirmed: the blueprint itself already documents
the real frontend lives in a separate, inaccessible repo) — `ArtifactRef`/the `artifact_update` SSE
event already exist for this exact purpose and are unchanged. Each builder only ever derives its
spec from data that's already real — never a fabricated chart over unchartable data, never an
invented per-connector field schema beyond what `app/api/v2/connections.py`'s real
`CreateConnectionRequest` already declares.
"""

import uuid
from typing import Any

from app.core.graph_state import AgentName, ArtifactRef
from shared.fabric.composition import WorkflowDefinition


def table_artifact(data: list[dict] | None, *, source: str, created_by: AgentName) -> ArtifactRef | None:
    if not data:
        return None
    return ArtifactRef(
        artifact_id=str(uuid.uuid4()),
        type="table",
        spec={
            "columns": sorted({key for row in data for key in row.keys()}),
            "rows": data,
            "source_connector": source,
        },
        created_by_agent=created_by,
    )


def document_artifact(
    *,
    filename: str,
    content_base64: str,
    created_by: AgentName,
    content_type: str | None = None,
    source_title: str | None = None,
    source_columns: list[str] | None = None,
    source_data: list[dict] | None = None,
) -> ArtifactRef:
    """For `reporting.render`-shaped output (`RenderOutput`: format/content_type/filename/
    size_bytes/content_base64) — a rendered document belongs in the artifact panel for download,
    never inlined as base64 text in `final_response`.

    `source_title`/`source_columns`/`source_data` retain the capability's real INPUT (RenderInput)
    that produced this document — the rendered bytes alone can't be turned into a different format
    later (Editable Artifacts increment: "turn this report into slides" needs the original tabular
    data, not the previously-rendered PDF's bytes). Omitted when the caller has no input payload to
    hand back (e.g. a non-reporting document producer), same "don't fabricate" posture as every
    other builder in this module."""
    spec: dict = {"filename": filename, "content_base64": content_base64, "content_type": content_type}
    if source_title is not None:
        spec["source_title"] = source_title
    if source_columns is not None:
        spec["source_columns"] = source_columns
    if source_data is not None:
        spec["source_data"] = source_data
    return ArtifactRef(
        artifact_id=str(uuid.uuid4()),
        type="document",
        spec=spec,
        created_by_agent=created_by,
    )


def _is_numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def chart_artifact(data: list[dict] | None, *, source: str, created_by: AgentName) -> ArtifactRef | None:
    """Only when the shape actually supports it — at least one field that's numeric in some row
    (the value) and at least one that isn't (the label) — same "return None, don't fabricate"
    discipline `table_artifact` already uses. A single-column or all-numeric/all-categorical shape
    has nothing meaningful to plot and returns None rather than guessing an axis."""
    if not data:
        return None
    columns = sorted({key for row in data for key in row.keys()})
    numeric_fields = [c for c in columns if any(_is_numeric(row.get(c)) for row in data)]
    categorical_fields = [c for c in columns if c not in numeric_fields]
    if not numeric_fields or not categorical_fields:
        return None
    return ArtifactRef(
        artifact_id=str(uuid.uuid4()),
        type="chart",
        spec={
            "chartType": "bar",
            "data": data,
            "encoding": {"x": categorical_fields[0], "y": numeric_fields},
            "source_connector": source,
        },
        created_by_agent=created_by,
    )


def workflow_editor_artifact(definition: WorkflowDefinition, *, source: str, created_by: AgentName) -> ArtifactRef:
    """Derived directly from `definition.steps`/`step.depends_on` — the exact structure
    `WorkflowGraph` already validates for real execution, not a re-derivation or a guess. Shows
    the graph that actually ran (a registered workflow or an ad hoc plan — both are
    `WorkflowDefinition`s by the time this is called)."""
    nodes = [
        {"id": step.id, "capability": step.capability, **({"for_each": step.for_each} if step.for_each else {})}
        for step in definition.steps
    ]
    edges = [{"from": dep, "to": step.id} for step in definition.steps for dep in step.depends_on]
    return ArtifactRef(
        artifact_id=str(uuid.uuid4()),
        type="workflow_editor",
        spec={
            "workflow_name": definition.name,
            "graph": {"nodes": nodes, "edges": edges},
            "source_connector": source,
        },
        created_by_agent=created_by,
    )


def dashboard_artifact(charts: list[ArtifactRef], *, source: str, created_by: AgentName) -> ArtifactRef | None:
    """Composes 2+ already-real chart artifacts into one dashboard spec. A "dashboard" of one
    chart is just that chart — returns None rather than wrapping a single chart pointlessly."""
    if len(charts) < 2:
        return None
    return ArtifactRef(
        artifact_id=str(uuid.uuid4()),
        type="dashboard",
        spec={"layout": "grid", "charts": [c.spec for c in charts], "source_connector": source},
        created_by_agent=created_by,
    )


def connection_wizard_artifact(connector_type: str, *, source: str, created_by: AgentName) -> ArtifactRef:
    """Fields mirror app/api/v2/connections.py's real CreateConnectionRequest exactly — no richer
    per-connector-type field schema exists anywhere in this codebase to draw from honestly (every
    connector either points at an admin_chat_connection_id it doesn't own the schema for, or reads
    a handful of free-form config keys with nothing declared upfront)."""
    return ArtifactRef(
        artifact_id=str(uuid.uuid4()),
        type="connection_wizard",
        spec={
            "connectorType": connector_type,
            "fields": [
                {"name": "connector_type", "type": "string", "value": connector_type, "readonly": True},
                {"name": "display_name", "type": "string", "required": True},
                {"name": "config", "type": "object", "required": False},
                {"name": "secret", "type": "string", "sensitive": True, "required": False},
                {"name": "is_default", "type": "boolean", "default": True},
            ],
            "submitAction": {"method": "POST", "path": "/api/v2/connections"},
            "source_connector": source,
        },
        created_by_agent=created_by,
    )
