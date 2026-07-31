# ADR-004 — Unified auth means adoption, not migration

**Status:** Accepted (Phase 1)

## Context

Three parallel authentication systems run in production today, confirmed against code:

- `shared.auth` — RS256 JWT, dual-key rotation, Vault Transit signing. Used by `chatbot_platform`
  (issuer) and `orchestrator` (verifier).
- `admin_chat` — a static `ADMIN_API_KEY` for admin routes plus hashed per-org API keys for tenant
  access. No JWT for org-scoped calls.
- `super_admin` — cookie sessions with its own token minting, unrelated to `shared.auth`.

`shared/auth/` is genuinely good code (RS256-only algorithm allowlist, 60s clock-skew tolerance,
secret-never-leaves-Vault signing). It is simply under-adopted.

## Decision

Phase 1 makes the **capability surface** the place where `shared.auth` is uniformly enforced. It does
not rewrite `shared.auth`, and does not migrate `admin_chat`'s or `super_admin`'s existing auth.

The `org_admin → org_viewer` role hierarchy is declared **locally** in
`orchestrator/app/fabric/host.py`, not added to `shared/auth/models.py`.

## Consequences

**Gained.** Every capability invocation is authorized the same way, against verified RS256 claims,
with no header-trust path. No live tenant's authentication changed, so nothing broke.

**Given up.** The platform is not actually unified yet — this is one surface adopting one system, not
three systems becoming one. Anyone reading "Shared Authentication and Authorization" as *done* would
be misled: `admin_chat`'s hashed-API-key path and `super_admin`'s sessions are untouched, and a
capability reaching admin_chat still authenticates with a per-tenant API key underneath.

Keeping the org-role hierarchy local also means **two role vocabularies now exist** (`shared.auth`'s
`claims:*`/`clinical:*` and the orchestrator's `org_*`), expanded together but declared apart. That is
deliberate — silently widening an authorization table three services consume is how one service's
convenience becomes another's privilege escalation — but it is duplication, and it should not persist.

## Revisit when

Consolidating the vocabularies is scheduled as its own change, with the blast radius across
`chatbot_platform` and `admin_chat` assessed properly. Migrating `admin_chat`'s org API keys to JWTs
is a separate, larger piece of work that needs a tenant-facing migration path.
