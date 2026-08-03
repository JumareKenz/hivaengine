"""
The Composition Engine's API surface — plan and execute declarative multi-capability workflows.

Deliberately as thin as `app/api/v2/capabilities.py`: this module only translates HTTP into calls
against the Planner/ExecutionEngine, which do all the real work. The same per-request
`CapabilityHost` the capability API already builds (`get_host`, imported from there rather than
duplicated) is reused unchanged as the Planner's `CapabilityIntrospector` — `CapabilityHost`
already satisfies that Protocol structurally (see `shared/fabric/ports/introspection.py`'s module
docstring), so no new adapter code was needed for planning.

Execution is different: a workflow's steps within one batch run concurrently
(`asyncio.gather`, see `ExecutionEngine.execute`), and the per-request host's audit sink is bound
to one `AsyncSession`, which is not safe for concurrent use. `HostCapabilityInvoker`
(`app/fabric/adapters.py`) already exists for exactly this — it opens a fresh `CapabilityHost`
with its own session per inner call — and is the same adapter `revenue_integrity.assess_claim`'s
5-way concurrent fan-out already relies on. Reused here unchanged, not reimplemented.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.v2.capabilities import get_host, to_context
from app.core.auth import get_current_user
from app.core.config import settings
from app.core.graph_state import UserContext
from app.fabric.adapters import HostCapabilityInvoker
from app.fabric.host import CapabilityHost
from app.fabric.workflows import get_workflow_registry
from shared.fabric.composition import ExecutionEngine, Planner, WorkflowExecutionContext, WorkflowResult
from shared.fabric.composition.errors import WorkflowError
from shared.fabric.composition.registry import WorkflowRegistry
from shared.fabric.composition.workflow import WorkflowDefinition
from shared.middleware.rate_limiting import RateLimitExceeded, RateLimiter

logger = logging.getLogger("hiva.api.workflows")

router = APIRouter(prefix="/api/v2/workflows", tags=["workflows"])

# Same reasoning as capabilities.py's _invoke_rate_limiter: one bucket per (tenant, workflow
# name), process-wide singleton matching get_workflow_registry()'s own lazy-singleton lifecycle.
_execute_rate_limiter = RateLimiter(
    requests_per_minute=settings.WORKFLOW_EXECUTE_RATE_LIMIT_PER_MINUTE,
    burst=settings.WORKFLOW_EXECUTE_RATE_LIMIT_BURST,
)


def _enforce_execute_rate_limit(user: UserContext, name: str) -> None:
    try:
        _execute_rate_limiter.check(f"{user.tenant_id}:{name}")
    except RateLimitExceeded as exc:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "rate_limited",
                "message": "Too many executions of this workflow; slow down and retry shortly.",
                "details": {"key": exc.key},
            },
        )


def get_workflows() -> WorkflowRegistry:
    return get_workflow_registry()


def _http_error(exc: WorkflowError) -> HTTPException:
    """One mapping for every typed workflow failure, driven by the error's own declared status
    code — same pattern as capabilities.py's `_http_error`."""
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message, "details": exc.details}
    )


class WorkflowSummary(BaseModel):
    name: str
    version: str
    title: str
    description: str
    required_permissions: list[str]
    read_only: bool
    steps: list[str]


class WorkflowStepOut(BaseModel):
    id: str
    capability: str
    version: str | None
    depends_on: list[str]
    continue_on_error: bool


class WorkflowDetail(WorkflowSummary):
    steps_detail: list[WorkflowStepOut]
    expected_outputs: list[str]
    tags: list[str]
    owner: str | None


def _to_summary(definition: WorkflowDefinition) -> WorkflowSummary:
    return WorkflowSummary(
        name=definition.name,
        version=definition.version,
        title=definition.title,
        description=definition.description,
        required_permissions=definition.required_permissions,
        read_only=definition.read_only,
        steps=[step.id for step in definition.steps],
    )


def _to_detail(definition: WorkflowDefinition) -> WorkflowDetail:
    return WorkflowDetail(
        **_to_summary(definition).model_dump(),
        steps_detail=[
            WorkflowStepOut(
                id=step.id,
                capability=step.capability,
                version=step.version,
                depends_on=step.depends_on,
                continue_on_error=step.continue_on_error,
            )
            for step in definition.steps
        ],
        expected_outputs=definition.expected_outputs,
        tags=definition.tags,
        owner=definition.owner,
    )


@router.get("", response_model=list[WorkflowSummary])
async def list_workflows(
    user: UserContext = Depends(get_current_user),
    workflows: WorkflowRegistry = Depends(get_workflows),
) -> list[WorkflowSummary]:
    return [_to_summary(d) for d in workflows.definitions()]


@router.get("/{name}", response_model=WorkflowDetail)
async def describe_workflow(
    name: str,
    version: str | None = Query(default=None),
    user: UserContext = Depends(get_current_user),
    workflows: WorkflowRegistry = Depends(get_workflows),
) -> WorkflowDetail:
    try:
        definition = workflows.resolve(name, version)
    except WorkflowError as exc:
        raise _http_error(exc)
    return _to_detail(definition)


class WorkflowValidateRequest(BaseModel):
    name: str
    version: str | None = Field(default=None, description="Pin an exact workflow version. Omit for the highest registered version.")


class WorkflowPlanOut(BaseModel):
    workflow: str
    valid: bool
    batches: list[list[str]]
    resolved_steps: dict[str, str] = Field(description="step id -> the exact capability@version it resolves to.")


@router.post("/validate", response_model=WorkflowPlanOut)
async def validate_workflow(
    body: WorkflowValidateRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
    host: CapabilityHost = Depends(get_host),
    workflows: WorkflowRegistry = Depends(get_workflows),
) -> WorkflowPlanOut:
    """Builds an `ExecutionPlan` for the caller's own context without executing anything — reports
    exactly what THIS caller could run, the same "catalogue filtered by role" precedent as
    `GET /api/v2/capabilities`."""
    try:
        definition = workflows.resolve(body.name, body.version)
        ctx = to_context(user, request)
        plan = await Planner(host).plan(definition, ctx)
    except WorkflowError as exc:
        raise _http_error(exc)

    return WorkflowPlanOut(
        workflow=definition.qualified_name,
        valid=True,
        batches=plan.batches,
        resolved_steps={step_id: planned.descriptor.qualified_name for step_id, planned in plan.steps.items()},
    )


class WorkflowExecuteRequest(BaseModel):
    name: str
    version: str | None = Field(default=None, description="Pin an exact workflow version. Omit for the highest registered version.")
    variables: dict = Field(default_factory=dict, description="Caller-supplied $var. parameters, e.g. claim_id.")
    connection_id: str | None = Field(default=None, description="Which registered connection steps act against. Defaults to the tenant's.")


@router.post("/execute", response_model=WorkflowResult)
async def execute_workflow(
    body: WorkflowExecuteRequest,
    request: Request,
    user: UserContext = Depends(get_current_user),
    host: CapabilityHost = Depends(get_host),
    workflows: WorkflowRegistry = Depends(get_workflows),
) -> WorkflowResult:
    """Plans, then runs, the workflow, returning the composed `WorkflowResult` — every step's raw
    result and evidence, plus the `expected_outputs` projection. Note what is NOT here: no
    workflow-specific branching, no bespoke auth, no second approval mechanism. Adding a workflow
    adds nothing to this function."""
    _enforce_execute_rate_limit(user, body.name)

    try:
        definition = workflows.resolve(body.name, body.version)
        cap_ctx = to_context(user, request, connection_id=body.connection_id)
        plan = await Planner(host).plan(definition, cap_ctx)
    except WorkflowError as exc:
        raise _http_error(exc)

    wf_ctx = WorkflowExecutionContext.from_capability_context(cap_ctx, variables=body.variables)
    engine = ExecutionEngine(HostCapabilityInvoker())
    return await engine.execute(plan, wf_ctx)
