# HIVA Orchestration Service — Phase B + Intelligence Fabric (Phase 1)

Conversation-first agent orchestration layer. This service does not reimplement HIVA's existing
NL2SQL/DHIS2/RAG/vetting logic — it calls into `admin_chat`, `chatbot_platform`, and
`super_admin` as tools from inside a LangGraph execution graph. See
`/root/Ecos/architecture/` (or wherever this blueprint lives in your checkout) for the full
target-state design; this README covers only what's actually built in this pass.

**This service is also the first host of the HIVA Intelligence Fabric** (`shared/fabric/` +
`app/fabric/`) — the platform layer every capability (Claimify, Reporting, Research, NL2SQL,
Forecasting, ...) plugs into through one contract, callable via `POST
/api/v2/capabilities/{name}/invoke` regardless of which service actually implements it. See
`/opt/hiva/docs/platform/README.md` for the platform-wide picture and
`/opt/hiva/docs/platform/adr/` for why it's built the way it is; this README's "Governance"
section below covers only how the fabric interacts with this service's own graph and
approval flow.

## What's implemented

**Graph** (`app/graph/build.py`): `planner -> router -> {data_agent | research_agent} ->
governance_gate`, with honest degradation for plan steps naming an agent that has no node yet
(`app/graph/nodes/capabilities.py`). Checkpointed on real Postgres (`AsyncPostgresSaver`, wired
in `app/main.py`'s lifespan) — a paused/in-flight turn survives a process restart, not just an
in-memory dict. Checkpoint `thread_id` is generated **per turn**, not per conversation (see
`app/api/v2/conversations.py`'s module docstring for why that distinction matters with
reducer-annotated state).

**Two agents, both domain-agnostic by construction** — neither one ever branches on
health-sector vocabulary; all of that lives inside whichever `Connector` a request resolves to:

- **Data Agent** — structured sources. Calls `query_data`, which resolves to a `Connector`:
  `universal_sql` (wraps admin_chat's `UniversalNL2SQLEngine` — the domain-agnostic default,
  works against any connected SQL/Mongo schema), `dhis2` (wraps admin_chat's DHIS2-specific NLQ
  route — the only file in this codebase that knows what a "facility" or "indicator" is), and
  `rest_api` (a generic connector for arbitrary tenant-registered REST APIs — no existing HIVA
  service to delegate to, so it does its own NL→endpoint-and-params translation via the shared
  LLM client, then summarizes the JSON response).
- **Research Agent** — documents/knowledge sources. Same `query_data` tool, defaults to the
  `documents` connector (wraps chatbot_platform's RAG engine via its public `/chat/{slug}` route
  — see `app/tools/internal/chatbot_platform_client.py`'s docstring for why that's the right,
  not-a-downgrade integration point). Planner (`app/graph/nodes/planner.py`) classifies each turn
  as `data` / `research` / `none` via one LLM call — never text-sniffed keywords.

`tests/test_data_agent_domain_agnostic.py` and `tests/test_research_agent.py` prove the
domain-agnostic claim by running each agent against a fake connector for a domain HIVA has never
touched, with zero changes to the agent/router/registry code.

**Persistence** (Postgres, `hiva_orchestrator` DB, Alembic-migrated — `app/models/`,
`app/repositories/`): tenants (bridges chatbot_platform's `org_id` JWT claim to an internal
UUID), conversations, messages (with reasoning trace + tool calls), artifacts, connections
(per-tenant connector config/credentials, Fernet-encrypted at rest — `app/core/crypto.py`), and
audit_events. The app connects as a separate, non-owner role (`hiva_orchestrator_app`) so
`audit_events`' `REVOKE UPDATE, DELETE` is a real guarantee, not a no-op against a table-owning
role (Postgres owners always bypass GRANT/REVOKE) — verified empirically, not just configured.

**Per-tenant connector credentials** (`app/tools/connectors/credential_resolver.py`,
`app/api/v2/connections.py`): `POST /api/v2/connections` registers a tenant's real
`universal_sql`/`rest_api`/`documents` connection (secret encrypted immediately, never plaintext
at rest); connectors resolve it per-call rather than falling back to a single shared dev key
(that fallback still exists, but only fires when `ENVIRONMENT=development`).

**Schema introspection** (`admin_chat`'s `app/core/universal_nl2sql.py::resolve_schema()` +
`GET /api/v2/platform/schema`, new in this pass): exposes the structured table/column dict
`UniversalNL2SQLEngine` already builds internally for every query, instead of only ever folding
it into an NL answer. `UniversalSqlConnector.fetch_schema` consumes it directly.

**Real auth** (`app/core/auth.py`): RS256 JWT verification via `shared.auth.JWTProvider` against
`JWT_PUBLIC_KEY_PATH` (no Vault access needed here — verification only). No development-mode
header-trust bypass. `shared/auth`'s `TokenData` was extended (`org_role`/`organization_name`
fields) to actually carry the claims real org-scoped tokens use, rather than silently dropping
them.

**Governance** — a real human-in-the-loop pause, not a structural marker. A turn sent with
`"action": true` (`SendMessageRequest.action` / `TurnInput.wants_action` — an explicit client
signal, never LLM-classified) skips the planner's LLM entirely and routes straight to
`action_agent_node`, which proposes a state-changing action via whichever connector the turn's
`connector_hint` names (`params["connector_type"]`, defaulting to `rest_api`) without executing
it. `governance_gate_node` then calls LangGraph's `interrupt()` — a genuine, checkpointed pause
(verified: the process can restart mid-pause and resume correctly, since it's backed by the same
`AsyncPostgresSaver` as everything else). The client resumes via `POST
/api/v2/conversations/{id}/messages/{turn_id}/approval`; only on approval does the connector's
`execute_mutation` actually run — verified against a real external HTTP server that received the
request only after approval, never before. Two `AuditEvent` rows result from one logical action,
sharing a `call_id`: `pending_approval` (proposal) then `succeeded`/`failed`/`rejected` (outcome)
— the real proposal-then-outcome trail, not a single-mutable-record model.
`app/governance/audit.py`'s `AuditRepository` is the durable evidence trail underneath all of
this — hash-chained, with independently-checkable integrity (`verify_chain`): tampering via
direct DB access (bypassing the app, which has no UPDATE/DELETE grant) is detectable, not just
theoretically prevented. Concurrent writes for the same tenant are serialized via a Postgres
advisory transaction lock so they can't fork the chain.

Approval-gated mutations are connector-agnostic, not `rest_api`-specific: any connector exposing
`plan_mutation(instruction, ctx) -> <PlanModel>` / `execute_mutation(plan: dict, ctx) ->
ConnectorQueryResult` works with `action_agent_node`/`governance_gate_node` unmodified — neither
file imports a connector-specific plan type; `execute_mutation` takes the plan back as a plain
`dict` (round-tripped through the interrupt/checkpoint boundary as JSON) and validates it into its
own typed model internally. Two connectors implement this today: `rest_api` (arbitrary
tenant-registered REST mutations) and `reporting` (wraps admin_chat's generic outbound-email
route, `POST /api/v1/portal/notifications/email` — the "send this externally" case governance
exists for). Both were verified end-to-end through the real FastAPI app with real Postgres
checkpointing: `reporting`'s flow was proven by pausing on a proposed `NotificationPlan`,
approving it via the real `/approval` endpoint, and confirming a real email was sent through
admin_chat via Resend to Resend's official `delivered@resend.dev` test address — never sent
before approval.

**AI provider abstraction** (`app/providers/model_router.py`) adopts `shared/llm/client.py` as
the only path to a model. No token-level streaming from the LLM itself (`shared/llm/client.py`
has no streaming API) — SSE (`app/streaming/sse.py`) fake-streams the final text client-side
after the graph run completes.

## What's explicitly NOT implemented yet

- Any agent beyond Data/Research (Knowledge Graph, Clinical, Workflow, Developer). "Reporting" so
  far exists only as a connector (`reporting`) behind the same generic action framework, not a
  distinct planner-recognized agent.
- Only `rest_api` and `reporting` connections support mutations today
  (`execute_action`/`action_agent_node`) — no equivalent for a mutating DHIS2/documents action yet.
- The approval flow supports exactly one pending action per turn; a plan that proposed a second
  approval-gated step mid-resume would need `run_resume_stream` to handle a second
  `__interrupt__` (documented as a known limitation in its own docstring).
- DHIS2 connector still requires the acting user's own bearer token (admin_chat's DHIS2 NLQ
  routes are `require_org_member`-gated) — no service-scoped way to run one on a user's behalf
  with no human in the loop. Needed before a Workflow Agent can trigger DHIS2-backed automations.

## Running locally

```bash
cd services/ai/orchestrator
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in DATABASE_URL(_SYNC), CONNECTION_CRYPTO_KEY, JWT_PUBLIC_KEY_PATH, etc.

alembic upgrade head                     # app schema (tenants/conversations/.../audit_events)
python -m scripts.setup_checkpointer     # LangGraph's checkpoint tables (owner role, one-time)

uvicorn app.main:app --reload --port 8700
```

Requests need a real RS256 JWT (`Authorization: Bearer ...`) with `org_id`/`org_role` claims,
verified against `JWT_PUBLIC_KEY_PATH` — there is no header-trust dev bypass. For local testing
without a live issuer, mint one against a throwaway keypair and point `JWT_PUBLIC_KEY_PATH` at
its public half (see `tests/test_auth.py` for the exact pattern).

```bash
curl -X POST localhost:8700/api/v2/conversations -H "Authorization: Bearer $TOKEN"
curl -N -X POST localhost:8700/api/v2/conversations/<id>/messages \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"text": "how many facilities reported last month?"}'
```

## Running tests

```bash
pytest -v
```

Most tests exercise graph nodes directly with fakes — no live network calls or real LLM
credentials needed (`app/graph/nodes/planner.py` defers its `shared.llm` import to inside
`plan_node` specifically so the rest of the graph stays unit-testable without the full provider
stack installed). A subset (`test_audit_chain.py`, connector schema tests using a local fake
server) exercises the real `hiva_orchestrator` Postgres database — a real instance must be
reachable at `DATABASE_URL`/`DATABASE_URL_SYNC` for those to pass.

`pytest.ini` sets `asyncio_default_fixture_loop_scope`/`asyncio_default_test_loop_scope` to
`session` — the app's async DB engine is a module-level singleton bound to whatever event loop
first used it (correct for a real long-lived process), which conflicts with pytest-asyncio's
default of a fresh loop per test function.

## Adding a new connector (proving domain-agnosticism in practice)

1. Implement `app/tools/connectors/base.Connector` (`fetch_schema`, `query`, `test_connection`).
2. Register it in `app/tools/registry.build_default_connector_registry()`.
3. Callers select it via `TurnInput.connector_hint`, or a tenant's registered `connections` row
   (`POST /api/v2/connections`) — no change to `data_agent.py`/`research_agent.py`, `router.py`,
   or `registry.py`.

`tests/test_data_agent_domain_agnostic.py::FakeRetailInventoryConnector` is a worked example for
a domain HIVA has never touched.

## Adding a new agent

1. Write the node (see `app/graph/nodes/_shared_query_agent.py` if it's another "call a tool,
   report what came back" agent — Data and Research both just parametrize that shared body).
2. Add it to `app/graph/nodes/capabilities.py`'s `IMPLEMENTED_AGENTS`.
3. One `graph.add_node(...)` + one entry in `build.py`'s `_AGENT_NODE_BY_VALUE`.
4. Teach the planner's system prompt about the new choice (`app/graph/nodes/planner.py`).

Planner, Router, and GovernanceGate do not otherwise change.

## Known gaps worth fixing before this goes further

- `admin_chat/app/api/v1/portal/nlq.py`'s router mount prefix (assumed `/api/v1/portal` in
  `app/tools/internal/admin_chat_client.py::dhis2_resolve`) wasn't independently re-verified
  against the live `include_router` call — confirm before first integration test against a real
  admin_chat instance.
- `rest_api` connector's NL→endpoint translation is a single LLM call with no retry/clarification
  loop — a genuinely ambiguous question picks whichever endpoint the model guesses first.
