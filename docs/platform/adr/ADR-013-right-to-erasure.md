# ADR-013 — GDPR Art. 17 / NDPA right-to-erasure

**Status:** Accepted (2026-08-05, compliance remediation follow-on)

## Context

The August 5 compliance audit (HIPAA/GDPR/NDPA scope review, disk-level encryption cutover,
audit/chat/document PII redaction) confirmed a genuine, unaddressed gap: neither
`chatbot_platform` nor `hiva_orchestrator` had any erasure code (`grep -ril
"erasure|gdpr|purge_user|delete_user"` returns nothing in either repo). GDPR Art. 17 and Nigeria's
NDPA both require a working mechanism to delete a specific data subject's personal data on
request. This ADR records what was built, and — as important — what was deliberately left as a
disclosed gap rather than silently ignored.

Two hard edges surfaced during design, both escalated to the platform owner and answered:

1. **`audit_events` is hash-chained and append-only at the DB-grant level**
   (`hiva_orchestrator_app` has UPDATE/DELETE revoked — `alembic/versions/
   adbc3d146b0a_grant_least_privilege_role_no_update_...py`). Deleting a row breaks
   `verify_chain()` for every row after it. **Decision: tombstone in place, not exempt.** The
   audit trail is not treated as exempt from erasure — its identifying content is redacted and the
   chain is re-derived forward from that point, using the table's owner role (`hiva`), so
   `verify_chain()` still passes afterward.
2. **`phi_token_vault` has no way to look up "all rows for person X"** without decrypting every
   row in a tenant (it's keyed by `tenant_id` + `column_key` + `value_lookup_hash`, not by an
   identifiable person). **Decision: disclosed limitation, not built now.** This table only holds
   pseudonymized values pulled from a *connected tenant's own database* (a hospital's live
   system) — HIVA never held the identity mapping for that data independently, so that erasure
   obligation belongs to the tenant hospital, not to this platform. A future `phi_reidentify`-style
   decrypt-and-scan capability is named as a real option, not built here.

Scope is deliberately **HIVA's own two databases** (`chatbot_platform`, `hiva_orchestrator`) —
consistent with the standing "leave dhis" constraint from the disk-encryption work, this never
touches the co-tenant `dhis` database.

## Decision

**Two independent erasure surfaces**, matching the two services' separate databases and separate
auth:

- **chatbot_platform**: `DELETE /chatbots/{chatbot_id}/conversations/erase?external_user_id=...`
  (`app/api/v1/conversations.py`), a normal org-admin route behind the existing `get_current_org`
  dependency — no new approval mechanism invented for one service. Deletes `conversations`; their
  `messages` cascade at the DB level (`ondelete="CASCADE"` FK). A new index,
  `ix_conversations_external_user_id` (migration `011`), makes the lookup non-scanning.
  `chatbot_platform`'s `audit_logs` model was confirmed to have never been migrated into the live
  database (`relation "audit_logs" does not exist`) and `AuditLogger` is never instantiated
  anywhere in `app/` — genuinely dead code, not a data store this ADR needs to cover.

- **orchestrator**: `data.erase_user` (`app/fabric/user_erasure.py`), a new capability with
  `requires_approval=True` — the second capability in this codebase (after `data.reidentify`,
  ADR-011/ADR-012) to use the generalized capability-API-native approval gate
  (`POST /api/v2/capabilities/approvals/{approval_id}/decide`), for the identical reason: a
  destructive, rarely-invoked action that must never run on a hunch. On approval, it deletes (in
  FK-safe order) `messages` → `conversations` → `memories` for the target `user_id`, then deletes
  the LangGraph checkpointer state for that user's turns. Checkpointer tables
  (`checkpoints`/`checkpoint_blobs`/`checkpoint_writes`) are keyed by `thread_id`, which in this
  codebase's design is a per-turn `turn_id`, not `conversation_id` — the set of `turn_id`s to
  purge is discovered via `messages.content->>'turn_id'`, joined back from `conversations.user_id`.

**Audit tombstoning is a separate step** (`app/governance/tombstone.py::tombstone_actor`), run
after the main delete transaction commits:

- Connects as the table's **owner role** (`hiva`, via `settings.CHECKPOINTER_SETUP_DSN` — the same
  owner-role DSN `scripts/setup_checkpointer.py` and `test_audit_chain.py`'s tampering test already
  use for owner-only operations), never the app role, which is deliberately denied UPDATE/DELETE.
- Takes the same tenant-scoped advisory lock (`pg_advisory_xact_lock(hashtext(tenant_id))`)
  `AuditRepository.record()`/`verify_chain()` already use, so a concurrent `record()` call can
  never read a half-rewritten chain.
- Overwrites `actor_id` → `"[erased]"` and `details` → `{"_erased": true}` on every row matching
  the target actor, then recomputes `row_hash` for that row and **every later row in the tenant's
  chain** (not just matching ones — `prev_hash` links every row in sequence) using the exact same
  canonicalization `app/governance/audit.py::_row_hash` uses. The result is a chain
  indistinguishable in format from one that was never tampered with, and `verify_chain()` returns
  `is_valid=True` afterward.
- **Confirmed via direct code read + a live query** (not assumed): `audit_events.tenant_id` is the
  *internal* tenant UUID, resolved from the external `org_id` claim by
  `PostgresAuditSink.record()` through the same `TenantRepository.get_or_create_by_
  chatbot_platform_org_id` bridge `resolve_internal_tenant_id` uses — **not** `ctx.tenant_id`
  directly, despite a docstring nearby in `app/fabric/adapters.py` suggesting otherwise (a stale
  comment, not corrected as part of this change — out of this ADR's scope). `data.erase_user`
  tombstones against the resolved internal `tenant_uuid`, matching what
  `conversations`/`messages`/`memories` already use, not the raw external tenant claim.

**Not covered, confirmed not applicable:**
- **Qdrant** (`state_{org_id}` collections) — point payloads are `{text, chatbot_id, document_id,
  chunk_index}` only; no end-user identifier is ever stored there. Nothing to filter or delete by
  user.

**On-demand, not scheduled.** A real erasure request is individual and time-boxed — a human
requests it, an admin actions it. `chatbot_platform/app/tasks/cleanup_tasks.py::
purge_expired_data` (the only existing purge precedent, API-key expiry only) was reviewed as a
*pattern* to reuse (bulk async `delete()` inside `async_session()`) but rejected as the *trigger* —
this is not a Celery beat job.

## Consequences

**Gained.** A working, tested erasure path across both services' primary data stores, including
the previously-unsolved problem of erasing from a hash-chained append-only audit table without
losing its tamper-evidence property.

**Given up / disclosed, not solved:**
- `phi_token_vault` erasure for a data subject whose PHI was pseudonymized from a *connected
  tenant's own database* is not built — see Context, decision 2. This is a real gap if HIVA is
  ever the entity responsible for actioning that erasure rather than the tenant hospital.
- Any `audit_events` rows written before `PostgresAuditSink.record()`'s tenant-id bridging existed
  (if any — found via live query, not fully reconciled as part of this change) may not resolve to
  the same internal `tenant_uuid` `data.erase_user` tombstones against. Not remediated here.
- Free-text paraphrase: nothing in this platform re-scans an LLM-narrated response or a document
  chunk for a since-erased person's name/details after the fact — erasure only guarantees the
  structured source rows are gone, matching the same residual gap ADR-011 already disclosed for
  PHI de-identification generally.

## Revisit when

HIVA itself becomes the entity responsible for actioning a tenant hospital's own erasure
obligations against `phi_token_vault` — at that point, a `data.reidentify`-shaped
decrypt-and-scan-by-value capability (real, `requires_approval=True`, expensive per-row
decryption) is the named next step, not a redesign of the token vault itself.
