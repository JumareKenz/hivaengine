# ADR-007 — Platform-admin lifecycle needs no new auth mechanism

**Status:** Accepted (Phase 1.5)

## Context

Enable/disable/rollback is a platform-wide action — it affects every tenant, not just the caller's
own — unlike every other route on the capability surface, which is authorized against the caller's
own `org_admin`/`org_viewer` claim. A new authorization concept was needed.

Before designing one, `shared.auth` and the orchestrator's existing auth path were read in full.
Two things were already true:

- `shared.auth` defines `Roles.PLATFORM_ADMIN = "platform:admin"`, with a real `RoleHierarchy`
  entry, unused anywhere in the orchestrator.
- `app/core/auth.py`'s `get_current_user` already builds `UserContext.roles` as
  `list(token_data.roles)` — the raw JWT `roles` array — *before* appending `org_role`. And
  `app/fabric/host.py`'s `effective_roles()` already calls `RoleHierarchy.get_effective_roles()`,
  which already expands `platform:admin`.

A token minted with `"roles": ["platform:admin"]` was therefore already recognized, end to end,
by code that existed before this change.

## Decision

`app/core/admin_auth.py::require_platform_admin` is a ~15-line FastAPI dependency built entirely
from `get_current_user` and `effective_roles`. No change to `shared.auth`, `TokenData`, or
`get_current_user` itself.

## Consequences

**Gained.** Zero new attack surface in the authentication layer — the same verified RS256 path
every other route uses, with one additional role check layered on top. No second role vocabulary
invented for this one feature.

**Given up (a real, separate gap, not fixed here).** No token issuer in this environment mints
`platform:admin` tokens today. `chatbot_platform`'s `VaultTransitSigner` — the only issuer in this
codebase — only ever emits org-scoped claims (`org_id`/`org_role`). This dependency defines what a
future issuer's token would need to satisfy; it is not itself an issuer, and until one exists,
exercising these routes in a real deployment requires minting a token some other way (verified in
this phase's E2E tests via a locally-signed test keypair, matching every other auth test in this
codebase — never the live signing key).

## Revisit when

A real operator-facing way to mint `platform:admin` tokens is needed — either `chatbot_platform`
gains a platform-admin-scoped token type, or a separate, narrower administrative issuance path is
built. That is genuinely new work, deliberately out of scope here: this ADR is about the
authorization *check*, not about how a legitimate operator gets a credential that passes it.
