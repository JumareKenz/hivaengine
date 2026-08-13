"""
Mints short-lived, single-use tickets authorizing the standalone PHI resolver service (on the
HIVA Connect EC2 host) to decrypt a specific, bounded set of tokens for a specific tenant.

This is the load-bearing piece of the reidentification redesign: this orchestrator (Contabo, not
BAA-covered) must never decrypt PHI itself. `data.reidentify` and `data.resolve_provider_names`
(app/fabric/phi_reidentify.py, app/fabric/phi_resolve_provider_names.py) still do everything that
IS a decision — role/approval checks, the provider_identifier classification check — but instead
of opening `phi_vault_session()` and decrypting, they call `mint_resolve_ticket()` here and hand
the resulting ticket back to the CALLER, who redeems it directly against the resolver service.
This orchestrator never sees the resolved plaintext at all.

Signed with a dedicated RS256 keypair, deliberately NOT the same one `app/core/auth.py` verifies
login tokens against — this process has no signing access to chatbot_platform's login-token key
(phi_crypto.py's Vault policy is scoped away from `hiva-jwt-signing` by design), and reusing that
key for ticket issuance would mix two different trust boundaries even if it were possible. The
resolver service holds only the PUBLIC half — never a secret, safe to distribute to a box that
must never receive one.
"""

from __future__ import annotations

import time
import uuid
from functools import lru_cache
from pathlib import Path

import jwt
from pydantic import BaseModel

from app.core.config import settings

_TICKET_TYPE = "phi_resolve_ticket"
MAX_TOKENS_PER_TICKET = 200
"""Same bound this codebase already uses elsewhere for LLM-facing row batches
(MAX_ROWS_FOR_LLM_ANSWER/MAX_ROWS_FOR_FINDINGS) — a real ceiling, not a nicety: an unbounded
ticket would let one call ask the resolver to decrypt an unbounded number of values at once."""


class ResolveTicket(BaseModel):
    ticket: str
    resolve_url: str
    expires_in_seconds: int


@lru_cache
def _private_key() -> str:
    """Fails closed, matching phi_vault_database.py's own posture: no silent fallback to "don't
    sign" or a dev-mode bypass. Cached because reading a key file per call is unnecessary I/O for
    a value that never changes without a process restart."""
    if not settings.PHI_TICKET_SIGNING_PRIVATE_KEY_PATH:
        raise RuntimeError(
            "PHI_TICKET_SIGNING_PRIVATE_KEY_PATH is not configured — refusing to mint PHI "
            "resolve tickets. Generate a keypair (see config.py's comment) and set this to the "
            "private half's path."
        )
    path = Path(settings.PHI_TICKET_SIGNING_PRIVATE_KEY_PATH)
    if not path.exists():
        raise RuntimeError(f"PHI ticket signing private key not found at {path}.")
    return path.read_text()


def mint_resolve_ticket(tenant_id: uuid.UUID, tokens: list[str], *, purpose: str) -> ResolveTicket:
    """`purpose` is carried through for the resolver's own audit logging only (e.g.
    "reidentify"/"resolve_provider_names") — it grants nothing by itself; the token list is the
    actual authorization boundary."""
    if not tokens:
        raise ValueError("mint_resolve_ticket() called with an empty token list.")
    if len(tokens) > MAX_TOKENS_PER_TICKET:
        raise ValueError(
            f"Cannot mint a ticket for {len(tokens)} tokens — {MAX_TOKENS_PER_TICKET} is the max per ticket."
        )
    if not settings.PHI_RESOLVER_BASE_URL:
        raise RuntimeError(
            "PHI_RESOLVER_BASE_URL is not configured — refusing to mint a PHI resolve ticket with "
            "nowhere for the caller to redeem it."
        )

    now = int(time.time())
    ttl = settings.PHI_TICKET_TTL_SECONDS
    payload = {
        "iss": settings.PHI_TICKET_ISSUER,
        "type": _TICKET_TYPE,
        "tenant_id": str(tenant_id),
        "tokens": tokens,
        "purpose": purpose,
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + ttl,
    }
    ticket = jwt.encode(payload, _private_key(), algorithm="RS256")
    return ResolveTicket(
        ticket=ticket,
        resolve_url=f"{settings.PHI_RESOLVER_BASE_URL.rstrip('/')}/resolve",
        expires_in_seconds=ttl,
    )
