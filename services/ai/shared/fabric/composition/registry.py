"""
WorkflowRegistry — the same `(name, version)` keyed shape as `CapabilityRegistry`
(shared/fabric/registry/capability_registry.py), for the same reason: several versions of one
workflow can be served at once, and a contract change is a new version, not a breaking edit to
the one everybody calls.
"""

from shared.fabric.composition.errors import WorkflowAlreadyRegistered, WorkflowNotFound, WorkflowVersionNotFound
from shared.fabric.composition.workflow import WorkflowDefinition


def _sort_key(version: str) -> tuple[int, int, int]:
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)


class WorkflowRegistry:
    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], WorkflowDefinition] = {}

    def register(self, definition: WorkflowDefinition, *, replace: bool = False) -> None:
        key = (definition.name, definition.version)
        if key in self._by_key and not replace:
            raise WorkflowAlreadyRegistered(
                f"{definition.qualified_name} is already registered.",
                name=definition.name,
                version=definition.version,
            )
        self._by_key[key] = definition

    def resolve(self, name: str, version: str | None = None) -> WorkflowDefinition:
        if version is not None:
            definition = self._by_key.get((name, version))
            if definition is None:
                known = self.versions_of(name)
                if not known:
                    raise WorkflowNotFound(
                        f"No workflow named {name!r}. Available: {sorted(self.names()) or 'none'}.",
                        name=name,
                    )
                raise WorkflowVersionNotFound(
                    f"Workflow {name!r} has no version {version!r}. Available versions: {known}.",
                    name=name,
                    requested_version=version,
                    available_versions=known,
                )
            return definition
        return self._resolve_default(name)

    def _resolve_default(self, name: str) -> WorkflowDefinition:
        """Unversioned resolution: the highest registered version. Workflows have no `stability`
        field (unlike capabilities) — not requested, and speculating one now would be exactly the
        kind of unreviewed policy decision this platform's ADRs exist to avoid."""
        candidates = [d for (n, _), d in self._by_key.items() if n == name]
        if not candidates:
            raise WorkflowNotFound(
                f"No workflow named {name!r}. Available: {sorted(self.names()) or 'none'}.", name=name
            )
        return max(candidates, key=lambda d: _sort_key(d.version))

    def describe(self, name: str, version: str | None = None) -> WorkflowDefinition:
        return self.resolve(name, version)

    def names(self) -> list[str]:
        return sorted({name for name, _ in self._by_key})

    def versions_of(self, name: str) -> list[str]:
        matching = [d for (n, _), d in self._by_key.items() if n == name]
        return [d.version for d in sorted(matching, key=lambda d: _sort_key(d.version))]

    def definitions(self) -> list[WorkflowDefinition]:
        return sorted(self._by_key.values(), key=lambda d: (d.name, _sort_key(d.version)))

    def __len__(self) -> int:
        return len(self._by_key)

    def __contains__(self, name_or_key: str | tuple[str, str]) -> bool:
        if isinstance(name_or_key, tuple):
            return name_or_key in self._by_key
        return any(n == name_or_key for n, _ in self._by_key)
