"""
Renders the registered capability graph as Mermaid: capabilities grouped by their marketplace
`domain` (shared/fabric/contracts/capability.py::CapabilityDomain), with an edge for every real
`descriptor.dependencies` entry — so accidental cycles or architectural drift are visible to a
human before `CapabilityRegistry.validate_dependencies()` would have to catch them at startup.

Reads only the registry's public surface (`descriptors()`), not its private `_dependency_graph()`
— this is a rendering concern, not a registry-internal one, and duplicating a few lines of
dict-building here is cheaper than reaching into another module's implementation detail.
"""

from shared.fabric.contracts import CapabilityDescriptor
from shared.fabric.registry import CapabilityRegistry


def _mermaid_id(name: str) -> str:
    """Mermaid node/subgraph ids can't contain dots; `.` is the capability name's own namespace
    separator (`claims.validate`), so this is a display-safe substitution, not a renaming."""
    return name.replace(".", "_")


def _latest_by_name(registry: CapabilityRegistry) -> dict[str, CapabilityDescriptor]:
    """One node per capability *name*, not per (name, version) — a graph should show the
    platform's architecture, not every historical version still being served for compatibility."""
    latest: dict[str, CapabilityDescriptor] = {}
    for descriptor in registry.descriptors():
        current = latest.get(descriptor.name)
        if current is None or descriptor.sort_key > current.sort_key:
            latest[descriptor.name] = descriptor
    return latest


def render_mermaid(registry: CapabilityRegistry) -> str:
    """A `flowchart LR`, one subgraph per domain, one node per capability name, one edge per
    declared dependency that resolves to another node in the same registry (a dependency naming
    something unregistered is a `validate_dependencies()` failure, not something this renderer
    should silently draw or silently hide)."""
    by_name = _latest_by_name(registry)

    by_domain: dict[str, list[CapabilityDescriptor]] = {}
    for descriptor in by_name.values():
        label = descriptor.domain.value if descriptor.domain is not None else "undeclared"
        by_domain.setdefault(label, []).append(descriptor)

    lines = ["flowchart LR"]
    for domain_label in sorted(by_domain):
        title = domain_label.replace("_", " ").title()
        lines.append(f'    subgraph {domain_label}["{title}"]')
        for descriptor in sorted(by_domain[domain_label], key=lambda d: d.name):
            lines.append(f'        {_mermaid_id(descriptor.name)}["{descriptor.name}"]')
        lines.append("    end")

    for descriptor in sorted(by_name.values(), key=lambda d: d.name):
        for dependency in sorted(descriptor.dependencies):
            if dependency in by_name:
                lines.append(f"    {_mermaid_id(descriptor.name)} --> {_mermaid_id(dependency)}")

    return "\n".join(lines)
