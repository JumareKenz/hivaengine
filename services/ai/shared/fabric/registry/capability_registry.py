"""
Resolves a capability name (optionally a specific version) to something executable.

Shaped after the orchestrator's proven `ConnectorRegistry` (app/tools/registry.py) — same
register/get/list surface, same "unknown key lists the known ones" error style — but keyed on
`(name, version)` so several versions of one capability can be served at once. That is what makes a
contract change a *new version* rather than a breaking edit to the one everybody calls.

Registration validates structurally (`isinstance(obj, Capability)` against the runtime_checkable
Protocol). That catches the common real mistake — a capability missing `health()`, or with a
descriptor that isn't a descriptor — at startup, where it belongs, instead of at 3am on the first
invocation. It does not check signatures; Python Protocols cannot, and pretending otherwise would
give false confidence.
"""

import logging

from shared.fabric.contracts import (
    Capability,
    CapabilityAlreadyRegistered,
    CapabilityDescriptor,
    CapabilityNotFound,
    CapabilityVersionNotFound,
    InvalidCapabilityGraph,
    Stability,
)

logger = logging.getLogger("hiva.fabric.registry")


class CapabilityRegistry:
    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], Capability] = {}

    def register(self, capability: Capability, *, replace: bool = False) -> None:
        """Add a capability. Raises on an existing `(name, version)` unless `replace=True`.

        Re-registering the same version silently would mean whichever import happened to run last
        wins — an ordering-dependent bug that is invisible until two capabilities disagree.
        """
        # Rejected before the Protocol check, which a class object would otherwise pass: it carries
        # `descriptor`/`execute`/`health` as attributes exactly as its instances do. Registering the
        # class would defer the mistake to invocation time, where `execute()` is called unbound and
        # fails with a confusing "missing argument 'ctx'".
        if isinstance(capability, type):
            raise TypeError(
                f"Register a Capability *instance*, not the class {capability.__name__} itself "
                f"(pass {capability.__name__}())."
            )

        if not isinstance(capability, Capability):
            missing = [m for m in ("descriptor", "execute", "health") if not hasattr(capability, m)]
            raise TypeError(
                f"{type(capability).__name__} does not satisfy the Capability protocol "
                f"(missing: {missing or 'a required attribute'})."
            )

        descriptor = capability.descriptor
        if not isinstance(descriptor, CapabilityDescriptor):
            raise TypeError(
                f"{type(capability).__name__}.descriptor must be a CapabilityDescriptor, "
                f"got {type(descriptor).__name__}."
            )

        key = (descriptor.name, descriptor.version)
        if key in self._by_key and not replace:
            raise CapabilityAlreadyRegistered(
                f"{descriptor.qualified_name} is already registered.",
                name=descriptor.name,
                version=descriptor.version,
            )

        self._by_key[key] = capability
        logger.info("Registered capability %s (%s)", descriptor.qualified_name, descriptor.stability.value)

    def resolve(self, name: str, version: str | None = None) -> Capability:
        """Get one capability. `version=None` means "the version a caller who didn't think about
        versions should get" — see `_resolve_default` for that policy."""
        if version is not None:
            capability = self._by_key.get((name, version))
            if capability is None:
                known = self.versions_of(name)
                if not known:
                    raise CapabilityNotFound(
                        f"No capability named {name!r}. Available: {sorted(self.names()) or 'none'}.",
                        name=name,
                    )
                raise CapabilityVersionNotFound(
                    f"Capability {name!r} has no version {version!r}. Available versions: {known}.",
                    name=name,
                    requested_version=version,
                    available_versions=known,
                )
            return capability

        return self._resolve_default(name)

    def _resolve_default(self, name: str) -> Capability:
        """Policy for an unversioned request, in order:

        1. the highest STABLE version — a caller who didn't pin a version is asking for the one
           they can rely on, not the newest experiment;
        2. failing that, the highest non-deprecated version, so a capability that has not reached
           stable yet is still reachable without pinning;
        3. failing that, the highest version at all, so a fully deprecated capability still answers
           (with its deprecation metadata) instead of vanishing and breaking callers outright.
        """
        candidates = [c for (n, _), c in self._by_key.items() if n == name]
        if not candidates:
            raise CapabilityNotFound(
                f"No capability named {name!r}. Available: {sorted(self.names()) or 'none'}.", name=name
            )
        return self._pick_by_stability_tier(candidates)

    def resolve_among(self, name: str, allowed_versions: set[str]) -> Capability:
        """The same unversioned "prefer stable, then non-deprecated, then anything" selection as
        `resolve(name)`, restricted to a caller-supplied subset of that name's registered versions.

        This exists for exactly one reason: administrative disabling (`CapabilityHost`'s
        `LifecycleStore` check) must not be reimplemented as a second, competing selection policy.
        The registry stays pure — no Postgres, no knowledge that "disabled" exists at all, per
        ADR-001 — while `CapabilityHost` computes which versions are currently enabled (real I/O,
        a host-layer concern) and hands the *result* in here as plain data. The picking logic
        itself is identical either way, because it's the same method underneath.

        Raises `CapabilityNotFound` if `allowed_versions` is empty or names nothing registered —
        "every version of this capability is disabled" and "this capability doesn't exist" are
        deliberately not distinguished at this layer; the host adds that context (see
        `CapabilityDisabled`'s message) before this ever reaches a caller.
        """
        candidates = [
            c for (n, v), c in self._by_key.items() if n == name and v in allowed_versions
        ]
        if not candidates:
            raise CapabilityNotFound(
                f"No enabled version of {name!r} among {sorted(allowed_versions) or 'none'}.", name=name
            )
        return self._pick_by_stability_tier(candidates)

    @staticmethod
    def _pick_by_stability_tier(candidates: list[Capability]) -> Capability:
        for predicate in (
            lambda d: d.stability is Stability.STABLE,
            lambda d: d.stability is not Stability.DEPRECATED,
            lambda _d: True,
        ):
            tier = [c for c in candidates if predicate(c.descriptor)]
            if tier:
                return max(tier, key=lambda c: c.descriptor.sort_key)

        raise AssertionError("unreachable: the final predicate accepts everything")  # pragma: no cover

    def describe(self, name: str, version: str | None = None) -> CapabilityDescriptor:
        return self.resolve(name, version).descriptor

    def names(self) -> list[str]:
        return sorted({name for name, _ in self._by_key})

    def versions_of(self, name: str) -> list[str]:
        """Ascending by version number, not lexically — see CapabilityDescriptor.sort_key."""
        matching = [c.descriptor for (n, _), c in self._by_key.items() if n == name]
        return [d.version for d in sorted(matching, key=lambda d: d.sort_key)]

    def descriptors(self, *, include_deprecated: bool = True) -> list[CapabilityDescriptor]:
        """Every registered version. The catalog endpoint filters this by the caller's roles — that
        filtering is authorization and belongs to the host, not here."""
        found = [c.descriptor for c in self._by_key.values()]
        if not include_deprecated:
            found = [d for d in found if d.stability is not Stability.DEPRECATED]
        return sorted(found, key=lambda d: (d.name, d.sort_key))

    def _dependency_graph(self) -> dict[str, set[str]]:
        """One entry per registered *name* (not per version): a dependency is declared on a name,
        unversioned, so the graph is name-level even though the registry itself is keyed on
        (name, version). A name with several versions contributes the union of every version's
        declared dependencies — validating the strictest case rather than picking one version
        arbitrarily."""
        graph: dict[str, set[str]] = {name: set() for name in self.names()}
        for (name, _), capability in self._by_key.items():
            graph[name] |= set(capability.descriptor.dependencies)
        return graph

    def validate_dependencies(self) -> None:
        """Checks the *complete* registered graph for two failure modes a capability author could
        introduce: a dependency naming something that was never registered, and a cycle.

        Run once, explicitly, after all registration — explicit `register()` calls and
        entry-point `discover_capabilities()` — has finished. Registration order is not
        guaranteed (a plugin's dependency might register after the plugin itself), so validating
        per-`register()` call would be order-dependent and unreliable; validating the finished
        graph is not.

        Raises `InvalidCapabilityGraph` naming the exact missing dependency or the exact cycle —
        a host is meant to call this at startup and let it fail loudly, per the same "fail here,
        not at 3am on first use" principle `register()`'s structural check already follows.
        """
        graph = self._dependency_graph()

        for name, deps in graph.items():
            missing = deps - graph.keys()
            if missing:
                raise InvalidCapabilityGraph(
                    f"Capability {name!r} declares a dependency on "
                    f"{sorted(missing)!r}, which is not registered.",
                    capability=name,
                    missing_dependencies=sorted(missing),
                )

        # Standard white/grey/black DFS cycle detection, reporting the actual cycle path rather
        # than just "a cycle exists" — the path is what an author needs to fix it.
        state: dict[str, str] = {}  # name -> "visiting" | "done"
        path: list[str] = []

        def visit(name: str) -> None:
            if state.get(name) == "done":
                return
            if state.get(name) == "visiting":
                cycle = path[path.index(name):] + [name]
                raise InvalidCapabilityGraph(
                    f"Dependency cycle detected: {' -> '.join(cycle)}.", cycle=cycle
                )
            state[name] = "visiting"
            path.append(name)
            for dependency in graph[name]:
                visit(dependency)
            path.pop()
            state[name] = "done"

        for name in graph:
            visit(name)

    def resolution_order(self) -> list[str]:
        """Capability names in dependency order — every name appears after everything it depends
        on. For future diagnostics/UI use (e.g. checking a dependency's health before the
        capability that relies on it, or rendering a dependency graph); nothing in this codebase
        consumes it yet. Assumes `validate_dependencies()` has already been called — a cyclic or
        incomplete graph makes topological order undefined, and this method does not re-detect
        what validation already covers.
        """
        graph = self._dependency_graph()
        order: list[str] = []
        seen: set[str] = set()

        def visit(name: str) -> None:
            if name in seen:
                return
            seen.add(name)
            for dependency in graph.get(name, ()):
                visit(dependency)
            order.append(name)

        for name in sorted(graph):
            visit(name)
        return order

    def __len__(self) -> int:
        return len(self._by_key)

    def __contains__(self, name_or_key: str | tuple[str, str]) -> bool:
        if isinstance(name_or_key, tuple):
            return name_or_key in self._by_key
        return any(n == name_or_key for n, _ in self._by_key)
