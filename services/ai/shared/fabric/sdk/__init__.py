"""Typed async client for the HIVA capability surface. See client.py for why it stays thin."""

from shared.fabric.sdk.client import CapabilityHandle, HivaClient

__all__ = ["CapabilityHandle", "HivaClient"]
