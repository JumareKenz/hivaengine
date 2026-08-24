"""
POST /internal/hiu/debit
POST /internal/hiu/credit
GET  /internal/hiu/balance/{org_id}

The HIU ledger's internal surface — reached by admin_chat (via services/ai/shared/hiu/client.py)
for its hivalink/dhis2 gated routes, since chatbot_platform is the ledger's sole owner (see
services/ai/shared/hiu/__init__.py). chatbot_platform's own gated routes (documents/chatbots/
vetting) call app/services/hiu_ledger.py directly — no HTTP hop needed for same-service calls.

Same loopback + X-Internal-Secret posture as credentials.py in this package; see
_require_internal there for the security invariants this reuses unchanged.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.api.internal.credentials import _require_internal
from app.services import hiu_ledger

logger = logging.getLogger("hiva.platform.internal.hiu")

router = APIRouter(prefix="/internal/hiu", tags=["internal"])


class DebitRequest(BaseModel):
    org_id: str
    scope: str
    reference: Optional[str] = None
    category: Optional[str] = None
    action: Optional[str] = None


class CreditRequest(BaseModel):
    org_id: str
    amount: int
    reason: str
    reference: Optional[str] = None


class BalanceResponse(BaseModel):
    org_id: str
    balance: int


@router.post(
    "/debit",
    response_model=BalanceResponse,
    summary="[INTERNAL] Debit HIU for a gated call, or 402 if the balance is insufficient",
    include_in_schema=False,
)
async def debit(
    body: DebitRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> BalanceResponse:
    from shared.hiu import HiuDailyAllowanceExhausted, HiuInsufficientBalance  # lazy: see hiu_ledger.py's import convention

    _require_internal(request)
    try:
        new_balance = await hiu_ledger.debit(
            db, body.org_id, body.scope,
            reference=body.reference, category=body.category, action=body.action,
        )
    except HiuDailyAllowanceExhausted as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"message": str(exc), "code": "daily_allowance_exhausted", "resets_at": exc.resets_at},
        )
    except HiuInsufficientBalance as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"message": str(exc), "code": "insufficient_balance", "balance": exc.balance},
        )
    return BalanceResponse(org_id=body.org_id, balance=new_balance)


class DailyAllowanceRequest(BaseModel):
    org_id: str
    amount: int


@router.post(
    "/daily-allowance",
    summary="[INTERNAL] Put an org on the free daily-quota plan (self-service starter grant)",
    include_in_schema=False,
)
async def daily_allowance(
    body: DailyAllowanceRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    _require_internal(request)
    await hiu_ledger.set_daily_allowance(db, body.org_id, body.amount)
    return {"org_id": body.org_id, "daily_allowance": body.amount}


@router.post(
    "/credit",
    response_model=BalanceResponse,
    summary="[INTERNAL] Credit HIU (e.g. a Paystack top-up)",
    include_in_schema=False,
)
async def credit(
    body: CreditRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> BalanceResponse:
    _require_internal(request)
    new_balance = await hiu_ledger.credit(
        db, body.org_id, body.amount, reason=body.reason, reference=body.reference
    )
    return BalanceResponse(org_id=body.org_id, balance=new_balance)


@router.get(
    "/balance/{org_id}",
    response_model=BalanceResponse,
    summary="[INTERNAL] Read an org's current HIU balance",
    include_in_schema=False,
)
async def get_balance(
    org_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> BalanceResponse:
    _require_internal(request)
    balance = await hiu_ledger.get_balance(db, org_id)
    return BalanceResponse(org_id=org_id, balance=balance)
