# HIVA PHI Resolver

The only process that decrypts PHI post-HIVA-Connect-migration. Runs on the HIVA Connect EC2 host,
alongside its Postgres — the orchestrator (Contabo, not BAA-covered) never decrypts anything
itself; it mints a short-lived, single-use ticket and hands it to the caller, who redeems it
directly against this service's `/resolve` endpoint.

Deliberately standalone: no dependency on the orchestrator's codebase or the `shared/` package.
`app/phi_crypto.py`, `app/phi_key_manager.py`, `app/phi_token_service.py` are copies of the
orchestrator's originals (per the "reuse as-is" design decision) — kept byte-for-byte diffable,
not trimmed, even though `pseudonymize()` is never called here (the write/tokenize path stays
exclusively on the orchestrator).

## Before deploying

1. Generate the ticket-signing keypair (see `app/core/phi_ticket.py`'s comment on the orchestrator
   side for the exact `openssl` commands) — the orchestrator gets the private half, this service
   gets only `phi-ticket-public.pem`.
2. Run `migrations/001_create_used_tickets.sql` against HIVA Connect's Postgres, as a role with
   CREATE TABLE privilege (the app-level role this service otherwise runs as does not have DDL
   rights — confirmed live while building this).
3. Provision Vault AppRole credentials for this service — recommended: a **separate** AppRole
   (e.g. `hiva-phi-resolver`) scoped identically to the orchestrator's `hiva-orchestrator-phi`
   policy (`transit/{keys,encrypt,decrypt}/hiva-phi-*` only), not a shared one, so either box's
   credentials can be revoked independently.
4. Copy `PHI_MASTER_ENCRYPTION_KEY` from the orchestrator's own config — same value, required for
   any tenant key wrapped before Vault was configured.
5. Copy `.env.example` to `.env` and fill in every value.

See the ops runbook (Phase 0-6) already provided separately for the rest of the EC2-side setup
(Caddy/TLS, systemd, security groups, DNS).

## Known scope boundary

This design solves reidentification for **client-rendered** display (a browser redeeming a ticket
directly — chat, tables, dashboards). It does **not** yet cover server-side rendered exports
(`reporting.render`'s PDF/PPTX/DOCX output) — that rendering happens in the orchestrator/admin_chat
stack (Contabo), which would still need the resolved value in-process to embed it in a document,
reintroducing the exact problem this migration exists to close. Real exports need a separate
design (e.g. moving that rendering step into the BAA-covered environment too) — not built here,
flagged as a disclosed gap, not silently ignored.

## Verified (2026-08-06)

Live end-to-end proof, two fully separate processes/venvs, real HIVA Connect data: the
orchestrator minted a ticket for a real pseudonymized value; this service, independently and with
no code/import dependency on the orchestrator, verified the RS256 signature with only its public
key and decrypted the correct plaintext. Confirmed via `venv`'s `pip freeze` matching
`requirements.txt` exactly. The `/resolve` endpoint's single-use replay check was not exercised
end-to-end in this environment (needs `used_tickets` to exist, which needs step 2 above) — the
identical `INSERT ... ON CONFLICT` idiom it uses is already proven correct elsewhere in this
codebase (`phi_token_service.pseudonymize`'s own dedup logic).
