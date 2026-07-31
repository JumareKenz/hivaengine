"""Capability registration, version resolution, and plugin discovery."""

from shared.fabric.registry.capability_registry import CapabilityRegistry
from shared.fabric.registry.discovery import ENTRY_POINT_GROUP, discover_capabilities

__all__ = ["ENTRY_POINT_GROUP", "CapabilityRegistry", "discover_capabilities"]
