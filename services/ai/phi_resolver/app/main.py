"""
Standalone PHI resolver — HIVA Connect migration, reidentification path.

The only process that ever decrypts a PHI value post-migration. Runs on the HIVA Connect EC2 host,
alongside its Postgres — the orchestrator (Contabo, not BAA-covered) never decrypts anything
itself anymore; it mints a short-lived, single-use ticket (app/core/phi_ticket.py there) and the
CALLER (a browser, typically) redeems it directly against this service's one real endpoint below.
This service never talks back to the orchestrator at all — it has no knowledge of it beyond
verifying a signature with its public key.

Deliberately minimal: one dependency-light FastAPI app, no LangGraph/spaCy/heavy ML stack — see
this service's own README for why (RAM budget on the box it shares with Postgres).
"""

import logging
import uuid

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.config import settings
from app.database import async_session
from app.phi_token_service import reidentify
from app.tickets import TicketAlreadyUsed, TicketError, TicketExpired, redeem

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("hiva.phi_resolver")

app = FastAPI(title="HIVA PHI Resolver", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_methods=["POST"],
    allow_headers=["Content-Type"],
    allow_credentials=False,
)


class ResolveRequest(BaseModel):
    ticket: str = Field(min_length=1)


class ResolveResponse(BaseModel):
    values: dict[str, str] = Field(
        description="token -> resolved value, for whichever of the ticket's tokens still exist. "
        "A token minted for a value that's since been deleted is silently omitted, not an error."
    )
    purpose: str


@app.get("/health")
async def health() -> dict:
    try:
        async with async_session() as session:
            await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:  # noqa: BLE001 — health check must report, never raise
        logger.warning("Health check DB connectivity failed: %s", exc)
        db_ok = False
    return {"status": "healthy" if db_ok else "degraded", "database_connected": db_ok}


@app.post("/resolve", response_model=ResolveResponse)
async def resolve(request: ResolveRequest) -> ResolveResponse:
    async with async_session() as session:
        try:
            resolved = await redeem(session, request.ticket)
        except TicketExpired as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
        except TicketAlreadyUsed as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
        except TicketError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))

        values: dict[str, str] = {}
        for token in resolved.tokens:
            value = await reidentify(session, resolved.tenant_id, token)
            if value is not None:
                values[token] = value

    logger.info(
        "Resolved %d/%d token(s) for tenant=%s purpose=%s jti=%s",
        len(values), len(resolved.tokens), resolved.tenant_id, resolved.purpose, resolved.jti,
    )
    return ResolveResponse(values=values, purpose=resolved.purpose)
