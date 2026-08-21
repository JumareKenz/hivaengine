"""Unit tests for app/services/hiu_ledger.py — the HIU real-time balance ledger.

Fakes just enough of AsyncSession's shape to exercise the conditional-UPDATE debit logic without
a live Postgres: a fake session tracks one org's balance as a plain int in memory and reacts to
the three SQLAlchemy Core statements debit()/credit() issue in order (ensure-row INSERT,
conditional UPDATE...RETURNING, HiuTransaction INSERT) by inspecting each statement's own
Python-level structure (its type and bound parameters), not compiled SQL text — same style as
tests/unit/test_api_key_scope.py's fakes.
"""

from unittest.mock import patch

import pytest
from sqlalchemy.sql.dml import Insert, Update

from app.services import hiu_ledger
from shared.hiu import HiuInsufficientBalance


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value

    def scalar_one(self):
        return self._value

    def first(self):
        return None if self._value is None else (self._value,)


class _LedgerSession:
    """Models one org's hiu_balances.balance as a plain int. The UPDATE hiu_ledger.py issues
    always sets balance to `HiuBalance.balance +/- amount` with exactly one bound integer
    parameter (the amount) — pulled directly from the compiled statement's params rather than
    parsed from SQL text, and the +/- direction read from whether the statement's WHERE clause
    is the debit's conditional guard (`balance >= amount`, present only on debit's UPDATE)."""

    def __init__(self, initial_balance: int):
        self.balance = initial_balance
        self.committed = False

    async def execute(self, stmt):
        if isinstance(stmt, Update):
            return self._apply_update(stmt)
        if isinstance(stmt, Insert):
            return _FakeResult(None)
        return _FakeResult(self.balance)  # a plain SELECT balance

    def _apply_update(self, stmt) -> _FakeResult:
        compiled = stmt.compile()
        amount = next(v for v in compiled.params.values() if isinstance(v, int))
        is_conditional_debit = stmt.whereclause is not None and ">=" in str(stmt.whereclause)

        if is_conditional_debit:
            if self.balance < amount:
                return _FakeResult(None)  # WHERE clause matches zero rows
            self.balance -= amount
        else:
            self.balance += amount
        return _FakeResult(self.balance)

    async def commit(self):
        self.committed = True


@pytest.mark.asyncio
async def test_debit_succeeds_and_decrements_balance():
    session = _LedgerSession(initial_balance=10)
    new_balance = await hiu_ledger.debit(session, "org-1", "documents", reference="req-1")
    assert new_balance == 2  # cost_for("documents") == 8
    assert session.balance == 2
    assert session.committed


@pytest.mark.asyncio
async def test_debit_raises_when_balance_insufficient():
    session = _LedgerSession(initial_balance=0)
    with pytest.raises(HiuInsufficientBalance) as exc:
        await hiu_ledger.debit(session, "org-1", "documents")
    assert exc.value.org_id == "org-1"
    assert exc.value.scope == "documents"
    assert exc.value.balance == 0
    assert session.balance == 0  # unchanged — no partial debit


@pytest.mark.asyncio
async def test_debit_uses_the_scope_specific_cost():
    session = _LedgerSession(initial_balance=10)
    new_balance = await hiu_ledger.debit(session, "org-1", "vetting")  # cost_for("vetting") == 10
    assert new_balance == 0


@pytest.mark.asyncio
async def test_credit_increments_balance():
    session = _LedgerSession(initial_balance=3)
    new_balance = await hiu_ledger.credit(session, "org-1", 100, reason="paystack_topup", reference="txn-1")
    assert new_balance == 103


@pytest.mark.asyncio
async def test_credit_rejects_non_positive_amount():
    session = _LedgerSession(initial_balance=3)
    with pytest.raises(ValueError):
        await hiu_ledger.credit(session, "org-1", 0, reason="bad")
    with pytest.raises(ValueError):
        await hiu_ledger.credit(session, "org-1", -5, reason="bad")


@pytest.mark.asyncio
async def test_get_balance_reads_current_value():
    session = _LedgerSession(initial_balance=42)
    assert await hiu_ledger.get_balance(session, "org-1") == 42


@pytest.mark.asyncio
async def test_debit_forwards_scope_category_and_action_to_lago():
    """A successful debit must report scope AND category/action to Lago as event properties
    under one stable metric code (see lago_client.py's docstring for why the code itself must
    not vary by action) — otherwise usage-analytics/plan overage billing can't distinguish which
    real action a charge came from."""
    session = _LedgerSession(initial_balance=10)
    with patch("app.services.hiu_ledger.emit_usage_event") as mock_emit:
        await hiu_ledger.debit(
            session, "org-1", "dhis2",
            reference="req-1", category="analytics_intelligence", action="trend_analysis",
        )
    mock_emit.assert_called_once_with(
        "org-1", "dhis2", 4, reference="req-1", category="analytics_intelligence", action="trend_analysis",
    )


@pytest.mark.asyncio
async def test_debit_forwards_none_category_action_when_not_action_aware():
    session = _LedgerSession(initial_balance=10)
    with patch("app.services.hiu_ledger.emit_usage_event") as mock_emit:
        await hiu_ledger.debit(session, "org-1", "vetting")
    mock_emit.assert_called_once_with("org-1", "vetting", 10, reference=None, category=None, action=None)
