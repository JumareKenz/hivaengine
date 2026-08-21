"""
Verifies resolve tickets minted by the orchestrator's app/core/phi_ticket.py. Signature + expiry
verification alone (via PyJWT) already proves a ticket is genuine and unexpired — the additional
single-use check here (`used_tickets`) is defense-in-depth against replay within a ticket's short
TTL: something that intercepts a ticket in flight (browser history, a proxy log) gets exactly one
redemption out of it, not unlimited redemptions until expiry.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from functools import lru_cache

import jwt
from jwt.exceptions import ExpiredSignatureError, InvalidTokenError
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import UsedTicket

_TICKET_TYPE = "phi_resolve_ticket"


class TicketError(Exception):
    """Base for every rejection reason below — app/main.py maps this to a 401."""


class TicketExpired(TicketError):
    pass


class TicketInvalid(TicketError):
    pass


class TicketAlreadyUsed(TicketError):
    pass


class ResolvedTicket:
    def __init__(self, tenant_id: uuid.UUID, tokens: list[str], purpose: str, jti: str) -> None:
        self.tenant_id = tenant_id
        self.tokens = tokens
        self.purpose = purpose
        self.jti = jti


@lru_cache
def _public_key() -> str:
    """Fails closed: no public key configured means this service cannot verify anything and must
    refuse every request, not silently trust unsigned/unverifiable tickets."""
    path = Path(settings.PHI_TICKET_PUBLIC_KEY_PATH)
    if not path.exists():
        raise RuntimeError(f"PHI ticket public key not found at {path}.")
    return path.read_text()


def _decode(ticket: str) -> dict:
    try:
        claims = jwt.decode(
            ticket, _public_key(), algorithms=["RS256"], issuer=settings.PHI_TICKET_ISSUER
        )
    except ExpiredSignatureError:
        raise TicketExpired("Ticket has expired.")
    except InvalidTokenError as exc:
        raise TicketInvalid(f"Invalid ticket: {exc}")

    if claims.get("type") != _TICKET_TYPE:
        # Belt-and-suspenders: a genuinely different keypair signs this ticket type than any
        # login/session token, so a token-confusion forgery is already structurally impossible —
        # this check just makes the failure explicit rather than accidental.
        raise TicketInvalid(f"Unexpected ticket type {claims.get('type')!r}.")
    if not claims.get("tokens"):
        raise TicketInvalid("Ticket carries no tokens to resolve.")
    if not claims.get("tenant_id"):
        raise TicketInvalid("Ticket is missing tenant_id.")
    if not claims.get("jti"):
        raise TicketInvalid("Ticket is missing jti.")

    return claims


async def redeem(session: AsyncSession, ticket: str) -> ResolvedTicket:
    """Verifies the ticket, THEN marks it used — in that order, so a ticket that fails
    verification never consumes its single use. The `INSERT ... ON CONFLICT` is the actual
    single-use enforcement: a second redemption attempt for the same jti loses the race
    deterministically, whichever request reaches it first."""
    claims = _decode(ticket)
    jti = claims["jti"]

    stmt = pg_insert(UsedTicket).values(jti=jti).on_conflict_do_nothing(index_elements=["jti"])
    result = await session.execute(stmt)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise TicketAlreadyUsed(f"Ticket {jti!r} has already been redeemed.")

    if result.rowcount == 0:
        raise TicketAlreadyUsed(f"Ticket {jti!r} has already been redeemed.")

    return ResolvedTicket(
        tenant_id=uuid.UUID(claims["tenant_id"]),
        tokens=list(claims["tokens"]),
        purpose=claims.get("purpose", "unknown"),
        jti=jti,
    )
