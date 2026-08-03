"""
Declarative workflow definitions — the input to the Composition Engine.

`WorkflowDefinition` is plain Pydantic data, not a class an author writes: a workflow is
constructed the same way every other capability family registers itself in this codebase
(explicit Python-constructed data — see `orchestrator/app/fabric/registry.py`), so it round-trips
through `model_validate`/`model_dump` and is JSON-serializable without a bespoke loader. No YAML:
nothing in `services/ai` depends on a YAML library today, and adding one for this alone would be
exactly the "unnecessary framework" the brief prohibits — a loader can be layered on top later
without a redesign, since the shape is already data.

A step's `input` is a JSON template. Two placeholder forms are substituted by the Execution
Engine at run time — nothing else is interpreted, which is what keeps this pure data movement
rather than a business-logic-bearing expression language:

- `"$var.name"` — the workflow's own caller-supplied parameter (e.g. `claim_id`), read from
  `WorkflowExecutionContext.variables`.
- `"$steps.step_id.path.to.value"` — one already-existing value pulled out of an earlier step's
  raw JSON output by dotted path (or the whole output dict, if no path follows the step id). The
  referenced `step_id` MUST be declared in `depends_on` (enforced by `WorkflowGraph`), so the data
  dependency and the scheduling dependency can never silently diverge.

Substitution recurses through nested dicts/lists, so a step can build a templated request body —
including a single-row `data: list[dict]` payload for `reporting.render` — by placing these
placeholders anywhere in the template. It is still substitution, not computation: no value is
read, branched on, or transformed, only relocated. Real aggregation (e.g. summing amounts across
claims) already exists as legitimate business logic *inside* composite capabilities like
`revenue_integrity.portfolio_report`, and is deliberately not reimplemented generically here.

A third placeholder, `"$item"` / `"$item.path"`, is available ONLY inside a step whose own
`for_each` is set — it resolves to the current item during that step's fan-out (see
`ExecutionEngine`), the same dotted-path substitution `"$steps."` already uses, just against one
list item instead of a prior step's whole output. This is the one exception to "no computation":
`for_each` runs the step's capability once per item in a list (from `"$var."`or `"$steps."`,
whichever the referenced source resolves to), generalizing the hand-rolled fan-out loop
`revenue_integrity.portfolio_report` already does in Python — see `ExecutionEngine`'s module
docstring for the execution-side details (bounds, per-item failure handling).
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from shared.fabric.contracts import SEMVER_PATTERN

STEP_ID_PATTERN = r"^[a-z][a-z0-9_]*$"
CAPABILITY_NAME_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"

VAR_PREFIX = "$var."
STEP_PREFIX = "$steps."
ITEM_PREFIX = "$item"


class RetryPolicy(BaseModel):
    """Applied by the Execution Engine only to steps whose resolved capability descriptor has
    `permissions.mutating is False` — retrying a mutating call blindly is unsafe, and the engine
    checks that against the real descriptor rather than trusting a workflow author's say-so."""

    model_config = ConfigDict(frozen=True)

    max_attempts: int = Field(default=1, ge=1, le=5)
    backoff_seconds: float = Field(default=0.0, ge=0.0)


class WorkflowStep(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=STEP_ID_PATTERN)
    capability: str = Field(pattern=CAPABILITY_NAME_PATTERN)
    version: str | None = Field(default=None, pattern=SEMVER_PATTERN)

    input: dict[str, Any] = Field(default_factory=dict, description="A JSON template — see module docstring.")
    depends_on: list[str] = Field(default_factory=list)

    connection_id: str | None = Field(
        default=None,
        description="Multi-Connection Querying foundation: overrides the whole-run default "
        "connection for THIS step only — a literal connection id, or a \"$var.name\" reference "
        "resolved from the workflow's own variables (connection ids are created dynamically, so a "
        "workflow definition can't hardcode one). Lets two steps calling the same connector-backed "
        "capability (e.g. two research.query steps) each target a different connection in one "
        "run. None (the default, and every step before this field existed) means \"no override\" "
        "— identical to today's single whole-run connection_id behavior.",
    )

    for_each: str | None = Field(
        default=None,
        description="A \"$var.name\" or \"$steps.step_id[.path]\" reference to a list — when set, "
        "this step's capability runs once per item (see ExecutionEngine), and its `input` "
        "template may use \"$item\"/\"$item.path\" to refer to the current item. Whether the "
        "referenced value actually resolves to a list can only be checked at execution time (its "
        "length isn't known until the source step/var resolves) — this only validates the "
        "reference's shape.",
    )

    @field_validator("for_each")
    @classmethod
    def _for_each_has_a_known_prefix(cls, value: str | None) -> str | None:
        if value is not None and not (value.startswith(VAR_PREFIX) or value.startswith(STEP_PREFIX)):
            raise ValueError(f'for_each must start with "{VAR_PREFIX}" or "{STEP_PREFIX}", got {value!r}')
        return value

    retry: RetryPolicy | None = None
    timeout_seconds: float | None = Field(
        default=None,
        description="An ADDITIONAL ceiling on top of (never instead of) the capability's own "
        "declared permissions.timeout_seconds, which the host already enforces unconditionally.",
    )
    continue_on_error: bool = Field(
        default=False,
        description="If this step fails, the workflow continues with whatever remaining steps "
        "still have their dependencies satisfied, instead of halting here. Default is fail-fast: "
        "any step failure halts the run at that step. A step reached only through an "
        "ApprovalRequired halt is always skipped, regardless of this flag — there is no policy "
        "that continues past an unresolved approval.",
    )


class WorkflowDefinition(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(pattern=CAPABILITY_NAME_PATTERN)
    version: str = Field(pattern=SEMVER_PATTERN)
    title: str
    description: str
    steps: list[WorkflowStep] = Field(min_length=1)

    required_permissions: list[str] = Field(
        default_factory=list,
        description="Declared union of roles this workflow needs. Cross-checked by the Planner "
        "against what its steps' resolved descriptors actually require — a mismatch fails "
        "validation loudly rather than letting the declaration silently drift from reality.",
    )
    read_only: bool = Field(
        default=False,
        description="If set, every resolved step capability must have permissions.mutating is "
        "False — enforced by the Planner, not merely descriptive.",
    )
    expected_outputs: list[str] = Field(
        default_factory=list,
        description="Step ids to project into the final flat `output` dict as a convenience. "
        "Every step's raw result and evidence is always kept regardless of this list — this is a "
        "projection, not a replacement (never lose provenance).",
    )
    owner: str | None = None
    tags: list[str] = Field(default_factory=list)

    @property
    def qualified_name(self) -> str:
        return f"{self.name}@{self.version}"

    @model_validator(mode="after")
    def _check_step_ids(self) -> "WorkflowDefinition":
        ids = [step.id for step in self.steps]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"Duplicate step ids in workflow {self.name!r}: {duplicates}")

        unknown_expected = sorted(set(self.expected_outputs) - set(ids))
        if unknown_expected:
            raise ValueError(
                f"expected_outputs references unknown step ids in workflow {self.name!r}: "
                f"{unknown_expected}"
            )
        return self
