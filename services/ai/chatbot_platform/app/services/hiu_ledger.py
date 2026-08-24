"""The HIU ledger — chatbot_platform is its sole owner (see services/ai/shared/hiu/__init__.py
for why). Used directly by this service's own scoped routes (documents/chatbots/vetting) and,
over the internal HTTP API in app/api/internal/hiu.py, by admin_chat's hivalink/dhis2 surfaces.

Atomicity: a single conditional UPDATE (`WHERE balance >= amount`) is Postgres's own row-level
atomicity doing the work — no separate locking or caching layer needed. Two concurrent debits
against the same org serialize on the row lock the UPDATE takes; whichever commits second simply
sees the already-decremented balance and is correctly rejected if it would go negative.
"""

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hiu import HiuBalance, HiuTransaction
from app.services.lago_client import emit_usage_event


def _tomorrow_iso() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()


async def _ensure_balance_row(db: AsyncSession, org_id: str) -> None:
    await db.execute(
        pg_insert(HiuBalance)
        .values(org_id=org_id, balance=0)
        .on_conflict_do_nothing(index_elements=["org_id"])
    )


async def debit(
    db: AsyncSession,
    org_id: str,
    scope: str,
    *,
    reference: Optional[str] = None,
    category: Optional[str] = None,
    action: Optional[str] = None,
) -> int:
    """Debits HIU from org_id's balance. Returns the new balance. Raises HiuInsufficientBalance
    (without debiting anything) if the balance is too low — the conditional UPDATE's WHERE
    clause means an insufficient balance simply matches zero rows, never partially debits.

    A free-plan org (HiuBalance.daily_allowance is not NULL) is debited against its resetting
    daily quota instead — see that column's docstring for why this is mutually exclusive with
    `balance` rather than an additional check on top of it. Raises HiuDailyAllowanceExhausted
    (not HiuInsufficientBalance) when that quota — not the underlying balance — is what's out.

    category/action (pass both together) select a specific HIU_ACTIONS cost via
    cost_for_action() instead of the coarser cost_for(scope) default — use this whenever the
    caller knows precisely which of several distinct actions within one scope it's performing
    (one API-key scope commonly spans several real Intelligence categories; see e.g. admin_chat's
    portal/dhis2.py, which is all "dhis2" scope but ranges from cheap metadata lookups to
    genuine outlier/validation analysis to report generation)."""
    from shared.hiu import (  # lazy: see module import convention
        HiuDailyAllowanceExhausted,
        HiuInsufficientBalance,
        cost_for,
        cost_for_action,
    )

    amount = cost_for_action(category, action) if category and action else cost_for(scope)
    reason = f"debit:{category}.{action}" if category and action else f"debit:{scope}"

    await _ensure_balance_row(db, org_id)

    today = datetime.now(timezone.utc).date()

    # Lazy reset: zero a stale free-plan counter before checking the cap below. A rare
    # double-reset under concurrent requests is harmless (both write daily_used=0); the
    # capped-increment UPDATE further down is the part that actually needs to be atomic,
    # and is (same row-lock-via-conditional-UPDATE pattern as the balance path).
    await db.execute(
        update(HiuBalance)
        .where(
            HiuBalance.org_id == org_id,
            HiuBalance.daily_allowance.isnot(None),
            (HiuBalance.last_reset_date.is_(None)) | (HiuBalance.last_reset_date < today),
        )
        .values(daily_used=0, last_reset_date=today)
    )

    daily_allowance = (
        await db.execute(select(HiuBalance.daily_allowance).where(HiuBalance.org_id == org_id))
    ).scalar()

    if daily_allowance is not None:
        result = await db.execute(
            update(HiuBalance)
            .where(HiuBalance.org_id == org_id, HiuBalance.daily_used + amount <= HiuBalance.daily_allowance)
            .values(daily_used=HiuBalance.daily_used + amount)
            .returning(HiuBalance.balance)
        )
        row = result.first()
        if row is None:
            await db.commit()
            raise HiuDailyAllowanceExhausted(org_id, scope, _tomorrow_iso())

        # balance_after records the (untouched) running balance — free-plan debits don't touch
        # it — the ":daily" reason suffix is what marks this as a quota debit in the audit log.
        await db.execute(
            insert(HiuTransaction).values(
                id=uuid.uuid4(),
                org_id=org_id,
                delta=-amount,
                balance_after=row[0],
                reason=f"{reason}:daily",
                scope=scope,
                reference=reference,
            )
        )
        await db.commit()
        emit_usage_event(org_id, scope, amount, reference=reference, category=category, action=action)
        return row[0]

    result = await db.execute(
        update(HiuBalance)
        .where(HiuBalance.org_id == org_id, HiuBalance.balance >= amount)
        .values(balance=HiuBalance.balance - amount)
        .returning(HiuBalance.balance)
    )
    row = result.first()
    if row is None:
        current = (
            await db.execute(select(HiuBalance.balance).where(HiuBalance.org_id == org_id))
        ).scalar() or 0
        await db.commit()
        raise HiuInsufficientBalance(org_id, scope, current)

    new_balance = row[0]
    await db.execute(
        insert(HiuTransaction).values(
            id=uuid.uuid4(),
            org_id=org_id,
            delta=-amount,
            balance_after=new_balance,
            reason=reason,
            scope=scope,
            reference=reference,
        )
    )
    await db.commit()

    emit_usage_event(org_id, scope, amount, reference=reference, category=category, action=action)

    return new_balance


async def credit(
    db: AsyncSession, org_id: str, amount: int, *, reason: str, reference: Optional[str] = None
) -> int:
    """A real HIU purchase (Paystack/Stripe webhook) — also the free→paid transition point:
    clears daily_allowance back to NULL, since free and paid billing are mutually exclusive
    (see HiuBalance.daily_allowance's docstring). Not used for the self-service starter grant
    any more — that sets a daily allowance instead, via set_daily_allowance()."""
    if amount <= 0:
        raise ValueError(f"credit amount must be positive, got {amount}")

    await _ensure_balance_row(db, org_id)

    result = await db.execute(
        update(HiuBalance)
        .where(HiuBalance.org_id == org_id)
        .values(balance=HiuBalance.balance + amount, daily_allowance=None, daily_used=0)
        .returning(HiuBalance.balance)
    )
    new_balance = result.scalar_one()
    await db.execute(
        insert(HiuTransaction).values(
            id=uuid.uuid4(),
            org_id=org_id,
            delta=amount,
            balance_after=new_balance,
            reason=reason,
            scope=None,
            reference=reference,
        )
    )
    await db.commit()
    return new_balance


async def get_balance(db: AsyncSession, org_id: str) -> int:
    result = await db.execute(select(HiuBalance.balance).where(HiuBalance.org_id == org_id))
    return result.scalar() or 0


async def set_daily_allowance(db: AsyncSession, org_id: str, amount: int) -> None:
    """Puts an org on the free daily-quota plan (self-service setup's starter grant calls this
    instead of credit() — see that function's docstring for why the two are exclusive)."""
    if amount <= 0:
        raise ValueError(f"daily allowance must be positive, got {amount}")

    await _ensure_balance_row(db, org_id)
    await db.execute(
        update(HiuBalance)
        .where(HiuBalance.org_id == org_id)
        .values(daily_allowance=amount, daily_used=0, last_reset_date=datetime.now(timezone.utc).date())
    )
    await db.commit()


class UsageSummary:
    def __init__(self, balance: int, daily_allowance: int | None, daily_used: int, resets_at: str | None):
        self.balance = balance
        self.daily_allowance = daily_allowance
        self.daily_used = daily_used
        self.resets_at = resets_at


async def get_usage_summary(db: AsyncSession, org_id: str) -> UsageSummary:
    """Everything the Settings > Usage page (a Claude-style quota bar) needs in one call — see
    api/v1/billing.py's GET /hiu-usage."""
    row = (
        await db.execute(
            select(HiuBalance.balance, HiuBalance.daily_allowance, HiuBalance.daily_used, HiuBalance.last_reset_date)
            .where(HiuBalance.org_id == org_id)
        )
    ).first()
    if row is None:
        return UsageSummary(balance=0, daily_allowance=None, daily_used=0, resets_at=None)

    balance, daily_allowance, daily_used, last_reset_date = row
    today = datetime.now(timezone.utc).date()
    # Mirrors debit()'s lazy reset for display purposes only — doesn't write anything, so a
    # user checking their usage never mutates state, but still sees today's real 0 rather than
    # yesterday's stale count if no debit has happened yet today to trigger the real reset.
    if daily_allowance is not None and (last_reset_date is None or last_reset_date < today):
        daily_used = 0
    resets_at = _tomorrow_iso() if daily_allowance is not None else None
    return UsageSummary(balance=balance, daily_allowance=daily_allowance, daily_used=daily_used, resets_at=resets_at)
