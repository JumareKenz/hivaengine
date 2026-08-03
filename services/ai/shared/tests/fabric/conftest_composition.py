"""Fixtures shared across shared/tests/fabric/test_composition_*.py.

Deliberately domain-free, same reasoning as conftest.py's EchoCapability: these tests must prove
the Composition Engine's own contract holds, not anything about claims or healthcare.
"""

from typing import ClassVar

from pydantic import BaseModel

from shared.fabric.contracts import (
    ApprovalRequired,
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityError,
    CapabilityNotFound,
    CapabilityPermissions,
    CapabilityResult,
    ErrorInfo,
    Stability,
)


class StepInput(BaseModel):
    value: str = ""


class StepOutput(BaseModel):
    ok: bool = True
    confidence_score: float = 0.0
    value: str = ""


def make_descriptor(
    name: str,
    *,
    version: str = "0.1.0",
    required_roles: list[str] | None = None,
    mutating: bool = False,
    requires_approval: bool = False,
) -> CapabilityDescriptor:
    return CapabilityDescriptor(
        name=name,
        version=version,
        title=name,
        description="A step capability for composition engine tests.",
        category="test",
        stability=Stability.STABLE,
        permissions=CapabilityPermissions(
            required_roles=required_roles or [],
            mutating=mutating,
            requires_approval=requires_approval,
        ),
        input_model=StepInput,
        output_model=StepOutput,
    )


class FakeIntrospector:
    """Satisfies CapabilityIntrospector against an in-memory descriptor map — no orchestrator,
    no CapabilityHost, proving the Planner depends only on the port's shape."""

    def __init__(self, descriptors: dict[str, CapabilityDescriptor], *, disabled: set[str] | None = None) -> None:
        self._descriptors = descriptors
        self._disabled = disabled or set()

    def describe(self, name: str, version, ctx: CapabilityContext) -> CapabilityDescriptor:
        descriptor = self._descriptors.get(name)
        if descriptor is None:
            raise CapabilityNotFound(f"No capability named {name!r}.", name=name)
        if descriptor.permissions.required_roles and not (
            set(descriptor.permissions.required_roles) & set(ctx.roles)
        ):
            from shared.fabric.contracts import PermissionDenied

            raise PermissionDenied(f"Not authorized for {name!r}.", required_roles=descriptor.permissions.required_roles)
        return descriptor

    async def is_enabled(self, name: str, version=None) -> bool:
        return name not in self._disabled

    async def resolves_to(self, name: str):
        descriptor = self._descriptors.get(name)
        return descriptor.version if descriptor else None


class FakeInvoker:
    """Satisfies CapabilityInvoker. Records every call so tests can assert order/context; can be
    told to fail, error, or require approval for specific capability names."""

    def __init__(
        self,
        *,
        fail_on: set[str] | None = None,
        error_on: set[str] | None = None,
        approval_on: set[str] | None = None,
        outputs: dict[str, dict] | None = None,
    ) -> None:
        self.calls: list[tuple[str, dict, str | None]] = []
        self._fail_on = fail_on or set()
        self._error_on = error_on or set()
        self._approval_on = approval_on or set()
        self._outputs = outputs or {}
        self.attempts: dict[str, int] = {}
        # Separate from `calls` (a fixed 3-tuple many existing tests unpack positionally) so this
        # addition can't break them — Multi-Connection Querying foundation: records each
        # invocation's real ctx.connection_id, keyed by step_id, so a test can assert a specific
        # step's CapabilityContext carried the right per-step connection override.
        self.connection_ids_by_step: dict[str, str | None] = {}

    async def invoke(self, name, request, ctx, *, version=None) -> CapabilityResult:
        self.attempts[name] = self.attempts.get(name, 0) + 1
        self.calls.append((name, dict(request.payload), ctx.attributes.get("step_id")))
        self.connection_ids_by_step[ctx.attributes.get("step_id")] = ctx.connection_id

        if name in self._approval_on:
            raise ApprovalRequired(f"{name} requires approval.", capability=name)
        if name in self._error_on:
            raise CapabilityError(f"{name} blew up.")
        if name in self._fail_on:
            return CapabilityResult(
                success=False, capability=name, version="0.1.0",
                error=ErrorInfo(code="boom", message=f"{name} failed"),
                correlation_id=ctx.correlation_id,
            )

        output = {"ok": True, "confidence_score": 0.75, **self._outputs.get(name, {}), **request.payload}
        return CapabilityResult(
            success=True, capability=name, version="0.1.0", output=output,
            correlation_id=ctx.correlation_id, execution_ms=1,
        )


def make_capability_context(roles: list[str] | None = None) -> CapabilityContext:
    return CapabilityContext(tenant_id="tenant-1", user_id="user-1", roles=roles or ["org_admin"])
