-- Single-use enforcement for resolve tickets (app/tickets.py). Run this ONCE against HIVA
-- Connect's Postgres before starting the resolver service — it does not auto-create its own
-- tables at startup (deliberate: no ORM-driven schema changes for a security-sensitive service).
--
-- Safe to run alongside the existing phi_token_vault/phi_tenant_keys tables; this adds a new
-- table only, touches nothing else.

CREATE TABLE IF NOT EXISTS used_tickets (
    jti          VARCHAR(64) PRIMARY KEY,
    redeemed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Optional, once this is running for real: a periodic cleanup job (cron + psql, or a scheduled
-- task) to keep this table small — rows are tiny and tickets expire in seconds, so this is slow
-- to matter, not urgent to add on day one.
--   DELETE FROM used_tickets WHERE redeemed_at < now() - interval '1 day';
