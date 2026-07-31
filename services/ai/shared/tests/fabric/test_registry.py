"""Registry behaviour, including the version-resolution policy — which is the part most likely to
be quietly "simplified" later into `max(versions)` and thereby start handing callers experimental
code."""

import pytest

from shared.fabric.contracts import (
    CapabilityAlreadyRegistered,
    CapabilityNotFound,
    CapabilityVersionNotFound,
    Stability,
)
from shared.fabric.registry import CapabilityRegistry
from shared.tests.fabric.conftest import make_capability


@pytest.fixture
def registry() -> CapabilityRegistry:
    return CapabilityRegistry()


class TestRegistration:
    def test_registers_and_resolves(self, registry, echo_capability):
        registry.register(echo_capability)

        assert registry.resolve("test.echo") is echo_capability
        assert len(registry) == 1
        assert "test.echo" in registry

    def test_same_name_different_versions_coexist(self, registry):
        """The whole reason the key is (name, version): a contract change ships as a new version
        while existing callers keep working."""
        registry.register(make_capability("test.echo", "1.0.0", stability=Stability.STABLE))
        registry.register(make_capability("test.echo", "2.0.0", stability=Stability.STABLE))

        assert registry.versions_of("test.echo") == ["1.0.0", "2.0.0"]
        assert registry.resolve("test.echo", "1.0.0").descriptor.version == "1.0.0"

    def test_duplicate_version_is_rejected(self, registry, echo_capability):
        """Silently overwriting would make whichever import ran last win — invisible until two
        implementations disagree."""
        registry.register(echo_capability)

        with pytest.raises(CapabilityAlreadyRegistered):
            registry.register(make_capability("test.echo", "1.0.0"))

    def test_duplicate_version_can_be_replaced_explicitly(self, registry, echo_capability):
        registry.register(echo_capability)
        replacement = make_capability("test.echo", "1.0.0", title="Replaced")
        registry.register(replacement, replace=True)

        assert registry.resolve("test.echo").descriptor.title == "Replaced"
        assert len(registry) == 1

    def test_non_conforming_object_is_rejected_at_registration_time(self, registry):
        """Startup is where a malformed capability should fail, not the first invocation."""

        class MissingHealth:
            descriptor = make_capability().descriptor

            async def execute(self, request, ctx):  # pragma: no cover - never called
                ...

        with pytest.raises(TypeError, match="does not satisfy the Capability protocol"):
            registry.register(MissingHealth())

    def test_registering_the_class_instead_of_an_instance_is_rejected(self, registry):
        """A class object satisfies the runtime_checkable Protocol just as its instances do (it has
        the same attributes), so without an explicit guard this registers successfully and then
        fails at invocation time with an unbound `execute()` — a confusing, far-removed error."""
        from shared.tests.fabric.conftest import EchoCapability

        with pytest.raises(TypeError, match="instance"):
            registry.register(EchoCapability)

    def test_descriptor_of_the_wrong_type_is_rejected(self, registry):
        class BadDescriptor:
            descriptor = {"name": "test.echo", "version": "1.0.0"}

            async def execute(self, request, ctx):  # pragma: no cover - never called
                ...

            async def health(self):  # pragma: no cover - never called
                ...

        with pytest.raises(TypeError, match="must be a CapabilityDescriptor"):
            registry.register(BadDescriptor())


class TestResolution:
    def test_unknown_name_lists_what_is_available(self, registry, echo_capability):
        """Matches the existing ConnectorRegistry's error style — the message is the fix."""
        registry.register(echo_capability)

        with pytest.raises(CapabilityNotFound, match="test.echo"):
            registry.resolve("does.not.exist")

    def test_unknown_version_of_a_known_name_is_a_distinct_error(self, registry, echo_capability):
        """A caller can act on "v2 doesn't exist, v1 does" without string-matching a message."""
        registry.register(echo_capability)

        with pytest.raises(CapabilityVersionNotFound) as exc:
            registry.resolve("test.echo", "9.9.9")

        assert exc.value.details["available_versions"] == ["1.0.0"]

    def test_unversioned_request_prefers_highest_stable_over_newer_beta(self, registry):
        """The policy that matters: a caller who didn't pin a version wants the one they can rely
        on, not the newest experiment."""
        registry.register(make_capability("test.echo", "1.2.0", stability=Stability.STABLE))
        registry.register(make_capability("test.echo", "2.0.0", stability=Stability.BETA))
        registry.register(make_capability("test.echo", "3.0.0", stability=Stability.EXPERIMENTAL))

        assert registry.resolve("test.echo").descriptor.version == "1.2.0"

    def test_unversioned_request_orders_stable_versions_numerically(self, registry):
        registry.register(make_capability("test.echo", "2.0.0", stability=Stability.STABLE))
        registry.register(make_capability("test.echo", "10.0.0", stability=Stability.STABLE))

        assert registry.resolve("test.echo").descriptor.version == "10.0.0"

    def test_falls_back_to_highest_non_deprecated_when_nothing_is_stable(self, registry):
        """A capability that hasn't reached stable must still be reachable without pinning."""
        registry.register(make_capability("test.echo", "0.1.0", stability=Stability.EXPERIMENTAL))
        registry.register(make_capability("test.echo", "0.2.0", stability=Stability.BETA))

        assert registry.resolve("test.echo").descriptor.version == "0.2.0"

    def test_deprecated_is_avoided_but_still_served_when_it_is_all_there_is(self, registry):
        """Vanishing outright would break callers harder than answering with deprecation metadata."""
        registry.register(make_capability("test.echo", "1.0.0", stability=Stability.DEPRECATED))
        registry.register(make_capability("test.echo", "2.0.0", stability=Stability.DEPRECATED))

        assert registry.resolve("test.echo").descriptor.version == "2.0.0"

    def test_explicit_version_pin_beats_the_default_policy(self, registry):
        registry.register(make_capability("test.echo", "1.0.0", stability=Stability.STABLE))
        registry.register(make_capability("test.echo", "2.0.0", stability=Stability.EXPERIMENTAL))

        assert registry.resolve("test.echo", "2.0.0").descriptor.version == "2.0.0"


class TestCatalog:
    def test_descriptors_are_sorted_and_filterable(self, registry):
        registry.register(make_capability("b.two", "1.0.0"))
        registry.register(make_capability("a.one", "2.0.0"))
        registry.register(make_capability("a.one", "1.0.0", stability=Stability.DEPRECATED))

        assert [d.qualified_name for d in registry.descriptors()] == [
            "a.one@1.0.0",
            "a.one@2.0.0",
            "b.two@1.0.0",
        ]
        assert [d.qualified_name for d in registry.descriptors(include_deprecated=False)] == [
            "a.one@2.0.0",
            "b.two@1.0.0",
        ]

    def test_names_are_deduplicated_across_versions(self, registry):
        registry.register(make_capability("test.echo", "1.0.0"))
        registry.register(make_capability("test.echo", "2.0.0"))

        assert registry.names() == ["test.echo"]
