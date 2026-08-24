"""HIU (Hiva Intelligence Unit) — the cross-product usage/billing unit.

Two separable concerns, deliberately not solved by the same mechanism:

1. Real-time balance gate — "can this org make this call right now?" Owned by
   chatbot_platform (services/ai/chatbot_platform/app/services/hiu_ledger.py — a plain
   Postgres row with an atomic conditional UPDATE, not a new distributed-locking scheme).
   admin_chat reaches it over HTTP via HiuClient below, never a shared database connection —
   the same cross-service convention this codebase already uses for HivaTrace/Claimify
   (ADR-008: cross-service data access goes through the owning service's API, not a shared
   table read by two ORMs).

2. Invoicing / prepaid top-ups / revenue reporting — deliberately NOT built here. Investigated
   Lago and OpenMeter; neither offers a real-time balance check fast enough to gate a live
   request (Lago's own docs: the wallet balance "cannot... block a specific action before it
   runs"), so neither replaces (1). Both are used only as an async, best-effort usage-event
   sink for invoicing/analytics — see costs.py's docstring and chatbot_platform's
   app/services/lago_client.py.
"""

from .costs import HIU_ACTIONS, HIU_COSTS, HIU_PACKS, HIU_PLANS, cost_for, cost_for_action
from .client import HiuClient, HiuDailyAllowanceExhausted, HiuInsufficientBalance

__all__ = [
    "HIU_ACTIONS",
    "HIU_COSTS",
    "HIU_PACKS",
    "HIU_PLANS",
    "cost_for",
    "cost_for_action",
    "HiuClient",
    "HiuDailyAllowanceExhausted",
    "HiuInsufficientBalance",
]
