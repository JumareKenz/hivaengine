"""HIVA Claims Intelligence — the claims.* capability family (Phase 2A).

See docs/platform/PHASE2.md §4 for the full feature disposition and capabilities.py for the
family itself. Hosts register via `build_capabilities()` (ADR-008 injection)."""

from hiva_claims_intelligence.capabilities import ALL_CAPABILITY_CLASSES, build_capabilities

__version__ = "0.1.0"

__all__ = ["ALL_CAPABILITY_CLASSES", "build_capabilities", "__version__"]
