"""HTTP client for chatbot_platform's internal HIU ledger endpoints.

Used by any *other* service (currently: admin_chat) that needs to check/debit/credit an org's
HIU balance without a direct database connection — chatbot_platform is the sole owner of the
ledger table (see this package's __init__.py docstring for why).

Failure posture, deliberately asymmetric:
  - Network/5xx/timeout (the ledger service itself is down or unreachable): fail OPEN. debit()
    returns None rather than raising, and the caller proceeds as if the debit succeeded. This
    matches this codebase's own established posture elsewhere (admin_chat's rate_limiter.py:
    "If Redis is unavailable... the request is ALLOWED... avoids cascading failures"; chatbot_
    platform's _validate_org_api_key: "Platform DB unavailability is treated as key-not-found").
    A metering outage should degrade to "unmetered", never to "every product is down".
  - HTTP 402 (the ledger service is up and says this org's balance is genuinely insufficient):
    fail CLOSED. This is a real business decision the caller must respect, not an outage.
"""

from __future__ import annotations

import logging
from typing import Optional

import httpx

logger = logging.getLogger("hiva.hiu_client")


class HiuInsufficientBalance(Exception):
    def __init__(self, org_id: str, scope: str, balance: int):
        self.org_id = org_id
        self.scope = scope
        self.balance = balance
        super().__init__(
            f"Org {org_id} has insufficient HIU balance ({balance}) for '{scope}'"
        )


class HiuDailyAllowanceExhausted(Exception):
    """Distinct from HiuInsufficientBalance: a free-plan org used up today's quota, not a real
    balance shortfall — the fix is waiting for the daily reset, not buying a pack."""

    def __init__(self, org_id: str, scope: str, resets_at: str):
        self.org_id = org_id
        self.scope = scope
        self.resets_at = resets_at
        super().__init__(
            f"Org {org_id} has used its daily HIU allowance for '{scope}' — resets {resets_at}"
        )


class HiuClient:
    def __init__(self, base_url: str, service_key: str, *, timeout: float = 3.0):
        self._base_url = base_url.rstrip("/")
        self._service_key = service_key
        self._timeout = timeout

    async def debit(
        self,
        org_id: str,
        scope: str,
        *,
        reference: Optional[str] = None,
        category: Optional[str] = None,
        action: Optional[str] = None,
    ) -> Optional[int]:
        """Returns the new balance, or None if the ledger service could not be reached
        (fail-open — see module docstring). Raises HiuInsufficientBalance on a genuine 402.

        category/action (both required together, e.g. category="analytics_intelligence",
        action="trend_analysis") select a specific HIU_ACTIONS entry via cost_for_action()
        instead of the coarser per-scope default from cost_for(scope) — use these whenever the
        calling route knows precisely which of several distinct actions it's performing (see
        e.g. admin_chat's portal/dhis2.py, where one router spans several real Intelligence
        categories, not one flat per-scope cost)."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(
                    f"{self._base_url}/internal/hiu/debit",
                    json={
                        "org_id": org_id,
                        "scope": scope,
                        "reference": reference,
                        "category": category,
                        "action": action,
                    },
                    headers={"X-Internal-Secret": self._service_key},
                )
            if resp.status_code == 402:
                body = resp.json()
                detail = body.get("detail", body)
                if detail.get("code") == "daily_allowance_exhausted":
                    raise HiuDailyAllowanceExhausted(org_id, scope, detail.get("resets_at", ""))
                raise HiuInsufficientBalance(org_id, scope, detail.get("balance", 0))
            resp.raise_for_status()
            return resp.json()["balance"]
        except (HiuInsufficientBalance, HiuDailyAllowanceExhausted):
            raise
        except Exception as exc:
            logger.warning(
                "HIU ledger unreachable for org %s scope %s — proceeding unmetered: %s",
                org_id, scope, exc,
            )
            return None

    async def credit(
        self, org_id: str, amount: int, *, reason: str, reference: Optional[str] = None
    ) -> Optional[int]:
        """Same fail-open posture as debit(). A credit that silently fails to reach the ledger
        is a real problem (a paid top-up not landing) — callers of credit() should log/alert on
        a None return themselves rather than assume this method already did so loudly enough."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(
                    f"{self._base_url}/internal/hiu/credit",
                    json={"org_id": org_id, "amount": amount, "reason": reason, "reference": reference},
                    headers={"X-Internal-Secret": self._service_key},
                )
            resp.raise_for_status()
            return resp.json()["balance"]
        except Exception as exc:
            logger.warning("HIU ledger unreachable crediting org %s: %s", org_id, exc)
            return None

    async def get_balance(self, org_id: str) -> Optional[int]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(
                    f"{self._base_url}/internal/hiu/balance/{org_id}",
                    headers={"X-Internal-Secret": self._service_key},
                )
            resp.raise_for_status()
            return resp.json()["balance"]
        except Exception as exc:
            logger.warning("HIU ledger unreachable reading balance for org %s: %s", org_id, exc)
            return None
