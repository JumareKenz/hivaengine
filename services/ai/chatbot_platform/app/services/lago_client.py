"""Fire-and-forget usage-event emission to Lago (self-hosted, open-source usage-based billing).

Lago is used ONLY as an async sink for invoicing/revenue reporting — never the real-time
balance gate (see services/ai/shared/hiu/__init__.py for why: Lago's own wallet balance isn't
real-time enough to block a live request). A metered call must succeed or fail on the HIU
ledger's decision alone; Lago being slow, misconfigured, or entirely absent must never affect
that. Every call here is wrapped so it can only log, never raise or block.

Lago itself still needs a human to configure billing plans, billable metrics, and per-org
customer records through its own UI/API before these events translate into anything an invoice
reflects — provisioning that is a pricing decision, not something this module does for you.
"""

import asyncio
import logging
from typing import Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("hiva.lago_client")


async def _post_event(org_id: str, code: str, amount: int, reference: Optional[str]) -> None:
    if not settings.LAGO_API_URL or not settings.LAGO_API_KEY:
        return  # Lago not configured — silently skip, this is optional reporting infra

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(
                f"{settings.LAGO_API_URL.rstrip('/')}/api/v1/events",
                json={
                    "event": {
                        "transaction_id": reference or f"{org_id}:{code}:{asyncio.get_event_loop().time()}",
                        "external_customer_id": org_id,
                        "code": code,
                        "properties": {"hiu_amount": amount},
                    }
                },
                headers={"Authorization": f"Bearer {settings.LAGO_API_KEY}"},
            )
    except Exception as exc:
        logger.warning("Lago usage-event emission failed for org %s scope %s: %s", org_id, code, exc)


def emit_usage_event(org_id: str, scope: str, amount: int, *, reference: Optional[str] = None) -> None:
    """Fire-and-forget: schedules the event POST and returns immediately without awaiting it,
    so a slow or unreachable Lago never adds latency to the metered request it's reporting on."""
    try:
        asyncio.create_task(_post_event(org_id, scope, amount, reference))
    except RuntimeError:
        # No running event loop (e.g. called from a sync context/test) — skip rather than crash;
        # this is best-effort reporting, never load-bearing for the caller.
        logger.debug("emit_usage_event called with no running event loop — skipped")
