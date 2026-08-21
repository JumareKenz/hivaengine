"""Fire-and-forget usage-event emission to Lago (self-hosted, open-source usage-based billing).

Lago is used ONLY as an async sink for invoicing/revenue reporting — never the real-time
balance gate (see services/ai/shared/hiu/__init__.py for why: Lago's own wallet balance isn't
real-time enough to block a live request). A metered call must succeed or fail on the HIU
ledger's decision alone; Lago being slow, misconfigured, or entirely absent must never affect
that. Every call here is wrapped so it can only log, never raise or block.

Billing plans/metrics are provisioned by scripts/lago_billing_setup.py (see that file for the
plan design and how to (re-)run it) — this module only emits the raw events they bill against.

Every debit — regardless of scope/category/action — is emitted under ONE stable billable-metric
code, "hiu_consumption", with the scope/category/action recorded as event properties instead of
varying the code itself. This matters for the plan design: HIU pricing (HIU_PACKS) is a single
declining per-unit rate over *total* HIU volume, not a separate rate per action — so Lago's
graduated charge only needs to sum one metric. An earlier version of this module used
`action or scope` as the event code, which would have forced a separate billable metric (and a
separate graduated-charge block repeated on every plan) per action — unnecessary complexity that
doesn't match how HIU is actually priced, and it silently discarded scope/category by folding
them into the code. Properties preserve the full breakdown for usage analytics/dashboards.
"""

import asyncio
import logging
from typing import Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("hiva.lago_client")

HIU_CONSUMPTION_METRIC_CODE = "hiu_consumption"


async def _post_event(
    org_id: str, scope: str, amount: int, reference: Optional[str], category: Optional[str], action: Optional[str]
) -> None:
    if not settings.LAGO_API_URL or not settings.LAGO_API_KEY:
        return  # Lago not configured — silently skip, this is optional reporting infra

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(
                f"{settings.LAGO_API_URL.rstrip('/')}/api/v1/events",
                json={
                    "event": {
                        "transaction_id": reference
                        or f"{org_id}:{scope}:{asyncio.get_event_loop().time()}",
                        "external_customer_id": org_id,
                        "code": HIU_CONSUMPTION_METRIC_CODE,
                        "properties": {
                            "hiu_amount": amount,
                            "scope": scope,
                            "category": category,
                            "action": action,
                        },
                    }
                },
                headers={"Authorization": f"Bearer {settings.LAGO_API_KEY}"},
            )
    except Exception as exc:
        logger.warning("Lago usage-event emission failed for org %s scope %s: %s", org_id, scope, exc)


def emit_usage_event(
    org_id: str,
    scope: str,
    amount: int,
    *,
    reference: Optional[str] = None,
    category: Optional[str] = None,
    action: Optional[str] = None,
) -> None:
    """Fire-and-forget: schedules the event POST and returns immediately without awaiting it,
    so a slow or unreachable Lago never adds latency to the metered request it's reporting on."""
    try:
        asyncio.create_task(_post_event(org_id, scope, amount, reference, category, action))
    except RuntimeError:
        # No running event loop (e.g. called from a sync context/test) — skip rather than crash;
        # this is best-effort reporting, never load-bearing for the caller.
        logger.debug("emit_usage_event called with no running event loop — skipped")
