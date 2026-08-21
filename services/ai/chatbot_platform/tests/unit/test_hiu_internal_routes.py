"""Unit tests for app/api/internal/hiu.py — the internal debit/credit/balance endpoints
admin_chat's HiuClient calls. Exercises the route handlers directly (not through the ASGI
app/HTTP layer) with a fake Request and the same fake ledger session as test_hiu_ledger.py,
following this repo's established pattern for testing FastAPI dependencies/handlers directly.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.api.internal.hiu import CreditRequest, DebitRequest, credit, debit, get_balance
from tests.unit.test_hiu_ledger import _LedgerSession


def _fake_request(*, host: str = "127.0.0.1", secret_header: str = "correct-secret"):
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers={"X-Internal-Secret": secret_header},
    )


@pytest.mark.asyncio
async def test_debit_rejects_non_loopback_caller():
    session = _LedgerSession(initial_balance=10)
    request = _fake_request(host="203.0.113.5")
    with patch("app.core.config.settings.INTERNAL_BRIDGE_SECRET", "correct-secret"):
        with pytest.raises(HTTPException) as exc:
            await debit(DebitRequest(org_id="org-1", scope="documents"), request, session)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_debit_rejects_wrong_secret():
    session = _LedgerSession(initial_balance=10)
    request = _fake_request(secret_header="wrong-secret")
    with patch("app.core.config.settings.INTERNAL_BRIDGE_SECRET", "correct-secret"):
        with pytest.raises(HTTPException) as exc:
            await debit(DebitRequest(org_id="org-1", scope="documents"), request, session)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_debit_happy_path_returns_new_balance():
    session = _LedgerSession(initial_balance=10)
    request = _fake_request()
    with patch("app.core.config.settings.INTERNAL_BRIDGE_SECRET", "correct-secret"):
        result = await debit(DebitRequest(org_id="org-1", scope="documents"), request, session)
    assert result.balance == 2  # cost_for("documents") == 8


@pytest.mark.asyncio
async def test_debit_insufficient_balance_is_402():
    session = _LedgerSession(initial_balance=0)
    request = _fake_request()
    with patch("app.core.config.settings.INTERNAL_BRIDGE_SECRET", "correct-secret"):
        with pytest.raises(HTTPException) as exc:
            await debit(DebitRequest(org_id="org-1", scope="documents"), request, session)
    assert exc.value.status_code == 402


@pytest.mark.asyncio
async def test_credit_happy_path_returns_new_balance():
    session = _LedgerSession(initial_balance=3)
    request = _fake_request()
    with patch("app.core.config.settings.INTERNAL_BRIDGE_SECRET", "correct-secret"):
        result = await credit(
            CreditRequest(org_id="org-1", amount=50, reason="paystack_topup"), request, session
        )
    assert result.balance == 53


@pytest.mark.asyncio
async def test_get_balance_returns_current_value():
    session = _LedgerSession(initial_balance=42)
    request = _fake_request()
    with patch("app.core.config.settings.INTERNAL_BRIDGE_SECRET", "correct-secret"):
        result = await get_balance("org-1", request, session)
    assert result.balance == 42
