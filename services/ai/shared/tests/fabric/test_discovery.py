"""Proves the "plug in without modifying the core" requirement literally.

These tests build a real installable distribution on disk — a module plus `.dist-info` metadata with
an `entry_points.txt` — put it on `sys.path`, and let `importlib.metadata` find it. Nothing is
mocked, because a mocked entry point would prove only that the mock was called; the claim under test
is that a capability living in a *separate package this repository has never heard of* becomes
available with zero edits to `shared/fabric/` or to any host.
"""

import importlib
import sys
import textwrap

import pytest

from shared.fabric.registry import CapabilityRegistry, discover_capabilities

CAPABILITY_MODULE = '''
"""A capability defined entirely outside the HIVA codebase."""

from typing import ClassVar

from pydantic import BaseModel

from shared.fabric.contracts import (
    CapabilityDescriptor,
    CapabilityHealth,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    Stability,
)


class WidgetInput(BaseModel):
    widget_id: str


class WidgetOutput(BaseModel):
    status: str


class WidgetCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="thirdparty.widget",
        version="1.0.0",
        title="Widget",
        description="A capability from an unrelated installed package.",
        category="thirdparty",
        stability=Stability.STABLE,
        input_model=WidgetInput,
        output_model=WidgetOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx) -> CapabilityResult:
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output={"status": "ok"},
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


def build_two_widgets():
    """Factory form: one package exposing a family of capabilities."""
    second = type(
        "SecondWidget",
        (WidgetCapability,),
        {"descriptor": WidgetCapability.descriptor.model_copy(update={"name": "thirdparty.widget_two"})},
    )
    return [WidgetCapability(), second()]


BROKEN = "not a capability"
'''


def _install_distribution(root, *, group: str, entries: dict[str, str], dist_name: str) -> None:
    """Writes a module and the `.dist-info` metadata importlib.metadata reads. This is what `pip
    install` leaves behind, minus the parts nothing here consults."""
    (root / f"{dist_name}.py").write_text(CAPABILITY_MODULE)

    dist_info = root / f"{dist_name}-1.0.0.dist-info"
    dist_info.mkdir()
    dist_info.joinpath("METADATA").write_text(
        textwrap.dedent(f"""\
        Metadata-Version: 2.1
        Name: {dist_name}
        Version: 1.0.0
        """)
    )
    rendered = "\n".join(f"{name} = {value}" for name, value in entries.items())
    dist_info.joinpath("entry_points.txt").write_text(f"[{group}]\n{rendered}\n")


@pytest.fixture
def install_plugin(tmp_path, monkeypatch):
    """Installs a synthetic distribution and guarantees it leaves the interpreter as it found it."""
    installed: list[str] = []

    def _install(dist_name: str, entries: dict[str, str], group: str = "hiva.capabilities"):
        _install_distribution(tmp_path, group=group, entries=entries, dist_name=dist_name)
        monkeypatch.syspath_prepend(str(tmp_path))
        importlib.invalidate_caches()
        installed.append(dist_name)

    yield _install

    for dist_name in installed:
        sys.modules.pop(dist_name, None)


class TestEntryPointDiscovery:
    def test_capability_from_an_external_package_registers_with_no_core_change(self, install_plugin):
        """The headline requirement. Note nothing in shared/fabric or the orchestrator names
        `hiva_widgets` — it is found purely through installation metadata."""
        install_plugin("hiva_widgets", {"widget": "hiva_widgets:WidgetCapability"})
        registry = CapabilityRegistry()

        registered = discover_capabilities(registry, strict=True)

        assert registered == ["thirdparty.widget@1.0.0"]
        assert registry.resolve("thirdparty.widget").descriptor.title == "Widget"

    @pytest.mark.asyncio
    async def test_discovered_capability_is_actually_executable(self, install_plugin, ctx):
        """Registration that produced something un-runnable would be a hollow pass."""
        install_plugin("hiva_widgets_exec", {"widget": "hiva_widgets_exec:WidgetCapability"})
        registry = CapabilityRegistry()
        discover_capabilities(registry, strict=True)

        from shared.fabric.contracts import CapabilityRequest

        result = await registry.resolve("thirdparty.widget").execute(
            CapabilityRequest(payload={"widget_id": "w1"}), ctx
        )

        assert result.success is True
        assert result.output == {"status": "ok"}

    def test_factory_entry_point_returning_several_capabilities(self, install_plugin):
        """One package, a family of related capabilities — supported so plugins don't need one
        entry point per capability."""
        install_plugin("hiva_widget_family", {"widgets": "hiva_widget_family:build_two_widgets"})
        registry = CapabilityRegistry()

        registered = discover_capabilities(registry, strict=True)

        assert sorted(registered) == ["thirdparty.widget@1.0.0", "thirdparty.widget_two@1.0.0"]

    def test_a_broken_plugin_does_not_stop_the_host_from_starting(self, install_plugin, caplog):
        """A third-party plugin failing to load must not take down capabilities that do load."""
        install_plugin(
            "hiva_mixed",
            {"good": "hiva_mixed:WidgetCapability", "bad": "hiva_mixed:BROKEN"},
        )
        registry = CapabilityRegistry()

        registered = discover_capabilities(registry)

        assert registered == ["thirdparty.widget@1.0.0"]
        assert "hiva_mixed:BROKEN" in caplog.text

    def test_strict_mode_surfaces_the_failure_instead(self, install_plugin):
        """A controlled deployment where every plugin is first-party would rather fail fast."""
        install_plugin("hiva_strict", {"bad": "hiva_strict:BROKEN"})
        registry = CapabilityRegistry()

        with pytest.raises(TypeError, match="neither a Capability"):
            discover_capabilities(registry, strict=True)

    def test_no_plugins_installed_is_not_an_error(self):
        """The normal case today: the orchestrator registers its capabilities explicitly and no
        third-party distributions are installed."""
        registry = CapabilityRegistry()

        assert discover_capabilities(registry, group="hiva.capabilities.nonexistent") == []
        assert len(registry) == 0
