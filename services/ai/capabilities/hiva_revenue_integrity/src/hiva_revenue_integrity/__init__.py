"""HIVA Revenue Integrity — composite capabilities (revenue_integrity.*) that orchestrate the
claims.*, and later cdi.*/reporting.*, families through the Intelligence Fabric. See
docs/platform/PHASE2.md §2 and ADR-008."""

from hiva_revenue_integrity.capabilities import build_capabilities

__version__ = "0.1.0"

__all__ = ["build_capabilities", "__version__"]
