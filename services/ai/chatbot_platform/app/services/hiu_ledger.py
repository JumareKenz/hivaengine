"""The HIU ledger — chatbot_platform is its sole owner (see services/ai/shared/hiu/__init__.py
for why). Used directly by this service's own scoped routes (documents/chatbots/vetting) and,
over the internal HTTP API in app/api/internal/hiu.py, by admin_chat's hivalink/dhis2 surfaces.

Atomicity: a single conditional UPDATE (`WHERE balance >= amount`) is Postgres's own row-level
atomicity doing the work — no separate locking or caching layer needed. Two concurrent debits
against the same org serialize on the row lock the UPDATE takes; whichever commits second simply
sees the already-decremented balance and is correctly rejected if it would go negative.
"""

import uuid
from typing import Optional

from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hiu import HiuBalance, HiuTransaction
from app.services.lago_client import emit_usage_event


async def _ensure_balance_row(db: AsyncSession, org_id: str) -> None:
    await db.execute(
        pg_insert(HiuBalance)
        .values(org_id=org_id, balance=0)
        .on_conflict_do_nothing(index_elements=["org_id"])
    )


async def debit(
    db: AsyncSession, org_id: str, scope: str, *, reference: Optional[str] = None
) -> int:
    """Debits cost_for(scope) HIU from org_id's balance. Returns the new balance. Raises
    HiuInsufficientBalance (without debiting anything) if the balance is too low — the
    conditional UPDATE's WHERE clause means an insufficient balance simply matches zero rows,
    never partially debits."""
    from shared.hiu import HiuInsufficientBalance, cost_for  # lazy: see module import convention

    amount = cost_for(scope)
    await _ensure_balance_row(db, org_id)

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
            reason=f"debit:{scope}",
            scope=scope,
            reference=reference,
        )
    )
    await db.commit()

    emit_usage_event(org_id, scope, amount, reference=reference)

    return new_balance


async def credit(
    db: AsyncSession, org_id: str, amount: int, *, reason: str, reference: Optional[str] = None
) -> int:
    if amount <= 0:
        raise ValueError(f"credit amount must be positive, got {amount}")

    await _ensure_balance_row(db, org_id)

    result = await db.execute(
        update(HiuBalance)
        .where(HiuBalance.org_id == org_id)
        .values(balance=HiuBalance.balance + amount)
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
