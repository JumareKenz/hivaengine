"""
Plugin discovery — the mechanism behind "capabilities plug in without modifying the core".

A capability shipped in its own installed distribution declares itself in packaging metadata:

    # pyproject.toml of some future hiva-ocr package
    [project.entry-points."hiva.capabilities"]
    ocr = "hiva_ocr.capability:OcrCapability"

and this module finds it. Nothing in `shared/fabric/` or in the orchestrator is edited to add it —
which is the actual, testable meaning of the requirement, as opposed to "there's a list somewhere
that's easy to append to".

Entry points are used rather than a filesystem scan or a config file of import paths because they
are Python's standard, installation-scoped extension mechanism: a capability is discoverable exactly
when its package is installed in the environment, and uninstalling removes it. No path juggling, no
import-side-effect ordering, and it works identically in a container and in a venv.
"""

import logging
from importlib.metadata import entry_points
from typing import Any

from shared.fabric.contracts import Capability
from shared.fabric.registry.capability_registry import CapabilityRegistry

logger = logging.getLogger("hiva.fabric.discovery")

ENTRY_POINT_GROUP = "hiva.capabilities"


def _instantiate(loaded: Any) -> list[Capability]:
    """An entry point may point at a capability instance, a capability class, or a zero-argument
    factory returning either one or several.

    All three are accepted because they correspond to real, reasonable authoring styles: a stateless
    capability is naturally a class, one needing constructor wiring is naturally a factory, and a
    package exposing a family of related capabilities naturally returns a list. Forcing one style
    would just push boilerplate into every plugin.
    """
    # Class check MUST come first. `Capability` is runtime_checkable, and a *class* object carries
    # `descriptor`/`execute`/`health` as attributes just as its instances do — so
    # `isinstance(SomeCapabilityClass, Capability)` is True. Checking the Protocol first therefore
    # registers the class itself, and `execute()` is later called unbound, missing `self`.
    if isinstance(loaded, type):
        return [loaded()]

    if isinstance(loaded, Capability):
        return [loaded]

    if callable(loaded):
        produced = loaded()
        if isinstance(produced, (list, tuple)):
            return list(produced)
        return [produced]

    raise TypeError(
        f"Entry point resolved to {type(loaded).__name__}, which is neither a Capability, "
        "a Capability class, nor a factory returning one."
    )


def discover_capabilities(
    registry: CapabilityRegistry,
    *,
    group: str = ENTRY_POINT_GROUP,
    strict: bool = False,
) -> list[str]:
    """Load and register every capability advertised under `group`. Returns the qualified names
    registered.

    `strict=False` by default: one broken third-party plugin must not stop the host from starting
    and serving the capabilities that do load. The failure is logged with the offending entry point
    named. A host that would rather fail fast (a controlled deployment where every plugin is
    first-party) passes `strict=True`.
    """
    registered: list[str] = []

    for entry_point in entry_points(group=group):
        try:
            for capability in _instantiate(entry_point.load()):
                registry.register(capability)
                registered.append(capability.descriptor.qualified_name)
        except Exception:
            logger.exception(
                "Failed to load capability from entry point %r (%s); skipping.",
                entry_point.name,
                entry_point.value,
            )
            if strict:
                raise

    if registered:
        logger.info("Discovered %d capabilities from %r: %s", len(registered), group, registered)
    return registered
