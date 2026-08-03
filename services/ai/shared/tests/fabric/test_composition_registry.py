"""WorkflowRegistry — same (name, version) keyed shape and version-resolution policy as
CapabilityRegistry (shared/tests/fabric/test_registry.py)."""

import pytest

from shared.fabric.composition import WorkflowDefinition, WorkflowRegistry, WorkflowStep
from shared.fabric.composition.errors import WorkflowAlreadyRegistered, WorkflowNotFound, WorkflowVersionNotFound


def _definition(name: str = "test.flow", version: str = "0.1.0", **overrides) -> WorkflowDefinition:
    base = dict(name=name, version=version, title="t", description="d", steps=[WorkflowStep(id="a", capability="test.step")])
    base.update(overrides)
    return WorkflowDefinition(**base)


@pytest.fixture
def registry() -> WorkflowRegistry:
    return WorkflowRegistry()


class TestRegistration:
    def test_registers_and_resolves(self, registry):
        definition = _definition()
        registry.register(definition)

        assert registry.resolve("test.flow") == definition
        assert len(registry) == 1
        assert "test.flow" in registry

    def test_same_name_different_versions_coexist(self, registry):
        registry.register(_definition(version="1.0.0"))
        registry.register(_definition(version="2.0.0"))

        assert registry.versions_of("test.flow") == ["1.0.0", "2.0.0"]
        assert registry.resolve("test.flow").version == "2.0.0"  # unversioned -> highest

    def test_duplicate_version_is_rejected(self, registry):
        registry.register(_definition())
        with pytest.raises(WorkflowAlreadyRegistered):
            registry.register(_definition())

    def test_duplicate_version_can_be_replaced_explicitly(self, registry):
        registry.register(_definition())
        replacement = _definition(title="Replaced")
        registry.register(replacement, replace=True)
        assert registry.resolve("test.flow").title == "Replaced"

    def test_unknown_name_raises_not_found(self, registry):
        with pytest.raises(WorkflowNotFound):
            registry.resolve("nope.missing")

    def test_unknown_version_raises_version_not_found(self, registry):
        registry.register(_definition())
        with pytest.raises(WorkflowVersionNotFound):
            registry.resolve("test.flow", "9.9.9")

    def test_definitions_lists_everything_sorted(self, registry):
        registry.register(_definition(name="b.flow"))
        registry.register(_definition(name="a.flow"))
        assert [d.name for d in registry.definitions()] == ["a.flow", "b.flow"]

    def test_contains_supports_name_and_key(self, registry):
        registry.register(_definition())
        assert "test.flow" in registry
        assert ("test.flow", "0.1.0") in registry
        assert ("test.flow", "9.9.9") not in registry
