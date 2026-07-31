"""
Typed failures for the capability surface.

Every error carries a stable machine-readable `code` and an HTTP `status_code`, because this
hierarchy is the single translation point between "a capability failed" and "what the API returns".
Without that, each host would re-derive its own status mapping and two hosts would answer the same
failure differently — the exact drift this platform layer exists to prevent.

`CapabilityError` is deliberately NOT a Pydantic model: it's an exception first. `ErrorInfo` is the
serializable projection of one, and it's what crosses the wire (inside `CapabilityResult.error`).
"""

from typing import Any

from pydantic import BaseModel, Field


class ErrorInfo(BaseModel):
    """The wire form of a failure. Kept separate from the exception class so a result can carry a
    failure across a process boundary (or a checkpoint/resume pause) without pickling exceptions."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class CapabilityError(Exception):
    """Base for every failure the platform recognises.

    Subclasses set `code`/`status_code` as class attributes rather than accepting them per-instance:
    a failure mode is part of the contract, not something a call site invents on the fly.
    """

    code: str = "capability_error"
    status_code: int = 500

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_info(self) -> ErrorInfo:
        return ErrorInfo(code=self.code, message=self.message, details=self.details)


class CapabilityNotFound(CapabilityError):
    code = "capability_not_found"
    status_code = 404


class CapabilityVersionNotFound(CapabilityError):
    """Distinct from CapabilityNotFound on purpose — "you asked for v2 of something that exists at
    v1" is a different fix for the caller than "no such capability", and an SDK should be able to
    tell them apart without string-matching a message."""

    code = "capability_version_not_found"
    status_code = 404


class CapabilityAlreadyRegistered(CapabilityError):
    code = "capability_already_registered"
    status_code = 409


class InvalidCapabilityInput(CapabilityError):
    """Raised by the *host* after validating a payload against the declared input model — never by
    a capability hand-rolling its own validation. See contracts/capability.py's module docstring."""

    code = "invalid_input"
    status_code = 422


class PermissionDenied(CapabilityError):
    code = "permission_denied"
    status_code = 403


class ApprovalRequired(CapabilityError):
    """Not really an error — a control-flow signal that a mutating capability reached a governance
    gate and is waiting on a human. Modelled as an exception so a host that has no approval
    mechanism fails loudly rather than silently executing something that should have been gated."""

    code = "approval_required"
    status_code = 202


class CapabilityUnavailable(CapabilityError):
    """The capability is registered and permitted, but its upstream (a database, admin_chat,
    chatbot_platform, an external API) can't currently serve it."""

    code = "capability_unavailable"
    status_code = 503


class CapabilityTimeout(CapabilityError):
    """Raised by the host, never by a capability itself, when `execute()` outruns its declared
    `CapabilityPermissions.timeout_seconds`. 504, not 503: the difference matters to a caller —
    unavailable invites an immediate retry, a timeout on a (possibly non-idempotent) mutating
    capability does not."""

    code = "capability_timeout"
    status_code = 504


class CapabilityDisabled(CapabilityError):
    """Raised by the host when an authorized, otherwise-valid invocation targets a capability an
    operator has administratively disabled (`shared.fabric.ports.LifecycleStore`). Distinct from
    `CapabilityNotFound`/`CapabilityUnavailable`: this is neither "does not exist" nor "a
    transient upstream problem" — it is a deliberate operator decision, and the message says so."""

    code = "capability_disabled"
    status_code = 423  # Locked — a deliberate, addressable operator state, not a transient fault


class CapabilityExecutionFailed(CapabilityError):
    code = "execution_failed"
    status_code = 500


class InvalidCapabilityGraph(CapabilityError):
    """Raised by `CapabilityRegistry.validate_dependencies()` — a missing dependency or a cycle in
    the declared `dependencies` graph. Deliberately not tied to one HTTP request (there's no
    caller to answer): this is a startup-time configuration error, meant to fail a host's boot
    loudly rather than let a broken graph serve traffic and fail confusingly on first use."""

    code = "invalid_capability_graph"
    status_code = 500
