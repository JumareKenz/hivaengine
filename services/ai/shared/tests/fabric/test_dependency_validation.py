"""
`CapabilityRegistry.validate_dependencies()` and `resolution_order()`.

Both operate on the *complete* graph — validation runs once, after every explicit `register()` call
and entry-point `discover_capabilities()` call has finished, because registration order isn't
guaranteed (a plugin's declared dependency might register after the plugin itself). Tests build the
graph in a deliberately "wrong" registration order in several places to prove order doesn't matter.
"""

import pytest

from shared.fabric.contracts import InvalidCapabilityGraph
from shared.fabric.registry import CapabilityRegistry
from shared.tests.fabric.conftest import make_capability


@pytest.fixture
def registry() -> CapabilityRegistry:
    return CapabilityRegistry()


class TestExistenceValidation:
    def test_a_satisfied_dependency_graph_validates_cleanly(self, registry):
        registry.register(make_capability("a.parent", dependencies=["b.child"]))
        registry.register(make_capability("b.child"))

        registry.validate_dependencies()  # must not raise

    def test_no_dependencies_declared_anywhere_validates_trivially(self, registry):
        registry.register(make_capability("a.solo"))

        registry.validate_dependencies()  # must not raise

    def test_a_dependency_on_something_never_registered_is_caught(self, registry):
        registry.register(make_capability("a.parent", dependencies=["ghost.capability"]))

        with pytest.raises(InvalidCapabilityGraph) as exc:
            registry.validate_dependencies()

        assert exc.value.details["missing_dependencies"] == ["ghost.capability"]
        assert "a.parent" in exc.value.message

    def test_registration_order_does_not_matter(self, registry):
        """The dependency registers AFTER the dependent — exactly the case that makes per-register
        validation unreliable, and the reason validation is a separate, explicit final step."""
        registry.register(make_capability("a.parent", dependencies=["b.child"]))
        registry.register(make_capability("b.child"))

        registry.validate_dependencies()  # must not raise: both were present by the time this ran

    def test_a_dependency_can_be_satisfied_by_any_registered_version(self, registry):
        """Dependencies are declared on a name, unversioned — any registered version of that name
        satisfies existence."""
        registry.register(make_capability("a.parent", dependencies=["b.child"]))
        registry.register(make_capability("b.child", version="2.3.0"))

        registry.validate_dependencies()  # must not raise

    def test_multiple_missing_dependencies_are_all_reported(self, registry):
        registry.register(make_capability("a.parent", dependencies=["x.missing", "y.missing"]))

        with pytest.raises(InvalidCapabilityGraph) as exc:
            registry.validate_dependencies()

        assert exc.value.details["missing_dependencies"] == ["x.missing", "y.missing"]


class TestCycleDetection:
    def test_a_direct_cycle_is_caught(self, registry):
        registry.register(make_capability("a.one", dependencies=["b.two"]))
        registry.register(make_capability("b.two", dependencies=["a.one"]))

        with pytest.raises(InvalidCapabilityGraph, match="a.one -> b.two -> a.one|b.two -> a.one -> b.two"):
            registry.validate_dependencies()

    def test_a_self_dependency_is_a_cycle(self, registry):
        registry.register(make_capability("a.self", dependencies=["a.self"]))

        with pytest.raises(InvalidCapabilityGraph, match="a.self -> a.self"):
            registry.validate_dependencies()

    def test_an_indirect_three_node_cycle_is_caught(self, registry):
        registry.register(make_capability("a.one", dependencies=["b.two"]))
        registry.register(make_capability("b.two", dependencies=["c.three"]))
        registry.register(make_capability("c.three", dependencies=["a.one"]))

        with pytest.raises(InvalidCapabilityGraph) as exc:
            registry.validate_dependencies()

        cycle = exc.value.details["cycle"]
        assert cycle[0] == cycle[-1]  # the path returns to where it started
        assert set(cycle) == {"a.one", "b.two", "c.three"}

    def test_a_diamond_shaped_graph_is_not_mistaken_for_a_cycle(self, registry):
        """a -> b, a -> c, b -> d, c -> d: d is depended on twice but there is no cycle. A naive
        "has this node been seen before" check (rather than proper visiting-vs-done state) would
        false-positive here."""
        registry.register(make_capability("a.top", dependencies=["b.left", "c.right"]))
        registry.register(make_capability("b.left", dependencies=["d.bottom"]))
        registry.register(make_capability("c.right", dependencies=["d.bottom"]))
        registry.register(make_capability("d.bottom"))

        registry.validate_dependencies()  # must not raise


class TestResolutionOrder:
    def test_every_name_appears_after_what_it_depends_on(self, registry):
        registry.register(make_capability("c.leaf"))
        registry.register(make_capability("b.middle", dependencies=["c.leaf"]))
        registry.register(make_capability("a.top", dependencies=["b.middle"]))

        order = registry.resolution_order()

        assert order.index("c.leaf") < order.index("b.middle") < order.index("a.top")

    def test_includes_every_registered_name_exactly_once(self, registry):
        registry.register(make_capability("a.one"))
        registry.register(make_capability("b.two", version="1.0.0"))
        registry.register(make_capability("b.two", version="2.0.0"))  # same name, second version

        order = registry.resolution_order()

        assert sorted(order) == ["a.one", "b.two"]

    def test_a_diamond_still_orders_the_shared_dependency_first(self, registry):
        registry.register(make_capability("a.top", dependencies=["b.left", "c.right"]))
        registry.register(make_capability("b.left", dependencies=["d.bottom"]))
        registry.register(make_capability("c.right", dependencies=["d.bottom"]))
        registry.register(make_capability("d.bottom"))

        order = registry.resolution_order()

        assert order.index("d.bottom") < order.index("b.left")
        assert order.index("d.bottom") < order.index("c.right")
        assert order.index("b.left") < order.index("a.top")
        assert order.index("c.right") < order.index("a.top")

    def test_independent_capabilities_are_all_present_with_no_forced_relative_order(self, registry):
        registry.register(make_capability("a.one"))
        registry.register(make_capability("b.two"))

        assert set(registry.resolution_order()) == {"a.one", "b.two"}
