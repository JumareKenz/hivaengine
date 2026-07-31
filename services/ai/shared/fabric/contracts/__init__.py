"""Public surface of the capability contract. Import from here, not from the submodules —
the split between capability.py/context.py/errors.py is an internal organisation detail."""

from shared.fabric.contracts.capability import (
    SEMVER_PATTERN,
    Capability,
    CapabilityDescriptor,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    Stability,
)
from shared.fabric.contracts.context import CapabilityContext
from shared.fabric.contracts.errors import (
    ApprovalRequired,
    CapabilityAlreadyRegistered,
    CapabilityDisabled,
    CapabilityError,
    CapabilityExecutionFailed,
    CapabilityNotFound,
    CapabilityTimeout,
    CapabilityUnavailable,
    CapabilityVersionNotFound,
    ErrorInfo,
    InvalidCapabilityGraph,
    InvalidCapabilityInput,
    PermissionDenied,
)

__all__ = [
    "SEMVER_PATTERN",
    "ApprovalRequired",
    "Capability",
    "CapabilityAlreadyRegistered",
    "CapabilityContext",
    "CapabilityDescriptor",
    "CapabilityDisabled",
    "CapabilityError",
    "CapabilityExecutionFailed",
    "CapabilityHealth",
    "CapabilityNotFound",
    "CapabilityPermissions",
    "CapabilityRequest",
    "CapabilityResult",
    "CapabilityTimeout",
    "CapabilityUnavailable",
    "CapabilityVersionNotFound",
    "ErrorInfo",
    "HealthStatus",
    "InvalidCapabilityGraph",
    "InvalidCapabilityInput",
    "PermissionDenied",
    "Stability",
]
