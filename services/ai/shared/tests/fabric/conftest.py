"""Fixtures shared across platform-core tests.

The capability defined here is intentionally trivial and domain-free: these tests must prove the
*contract* holds, and a fixture that knew about claims or facilities would let a domain assumption
leak into the platform layer unnoticed.
"""

from typing import ClassVar

import pytest
from pydantic import BaseModel

from shared.fabric.contracts import (
    Capability,
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    Stability,
)


class EchoInput(BaseModel):
    message: str
    repeat: int = 1


class EchoOutput(BaseModel):
    echoed: str


class EchoCapability:
    """A minimal conforming capability. Note it does not inherit from anything — satisfying the
    Protocol structurally is the whole point (see capability.py's docstring)."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="test.echo",
        version="1.0.0",
        title="Echo",
        description="Returns its input, for contract tests.",
        category="test",
        stability=Stability.STABLE,
        permissions=CapabilityPermissions(required_roles=["org_viewer"]),
        input_model=EchoInput,
        output_model=EchoOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = EchoInput.model_validate(request.payload)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=EchoOutput(echoed=parsed.message * parsed.repeat).model_dump(),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


def make_descriptor(name: str = "test.echo", version: str = "1.0.0", **overrides) -> CapabilityDescriptor:
    base = {
        "name": name,
        "version": version,
        "title": "Echo",
        "description": "Returns its input.",
        "category": "test",
        "input_model": EchoInput,
        "output_model": EchoOutput,
    }
    base.update(overrides)
    return CapabilityDescriptor(**base)


def make_capability(name: str = "test.echo", version: str = "1.0.0", **overrides) -> Capability:
    """Builds a distinct capability class per call, so registry tests can register several."""
    descriptor = make_descriptor(name, version, **overrides)
    return type(f"Cap_{name.replace('.', '_')}_{version.replace('.', '_')}", (EchoCapability,), {"descriptor": descriptor})()


@pytest.fixture
def echo_capability() -> EchoCapability:
    return EchoCapability()


@pytest.fixture
def ctx() -> CapabilityContext:
    return CapabilityContext(tenant_id="tenant-1", user_id="user-1", roles=["org_admin"])
