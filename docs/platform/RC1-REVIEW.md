# HIVA Release Candidate 1 (RC1) Review

Date: 2026-07-31. Requested by the user before committing Phase 2's work — treat the platform
like a company preparing a 1.0 release: several days of review-only work across API, Capability,
Package, Documentation, Performance, Security, and Naming, before anything is committed.

**Status: both blockers fixed and verified (real HTTP round-trips + full test suite), 2026-07-31.
See §7.**

Every finding below traces to code actually read in this environment (file:line citations
throughout) or a command actually run — nothing here is estimated or assumed. Severities:
**blocker** (should not ship in 1.0 as-is), **should-fix** (real gap, not launch-blocking),
**accepted-gap** (intentional, already documented elsewhere in this codebase), **no-issue**
(checked, sound).

---

## 1. API Review

Scope: every `@router.*` route across orchestrator, admin_chat, and chatbot_platform (~150
routes).

| Dimension | Finding | Severity | Example |
|---|---|---|---|
| Errors | No shared error contract outside `/api/v2/capabilities`; 226 raw `HTTPException` sites across admin_chat (145) and chatbot_platform (81) — neither imports `shared/fabric/contracts/errors.py`'s typed taxonomy | **Blocker** | `chatbot_platform/app/api/v1/documents.py:27` |
| Rate limiting | The capability invoke surface (`POST /api/v2/capabilities/{name}/invoke`) — the route that can trigger real LLM calls, real cross-service HTTP, real claims/PHI processing — has **zero** rate limiting. Rate limiting exists elsewhere (admin_chat's `rate_limiter.py`, chatbot_platform's public ask endpoint) but not here | **Blocker** | `orchestrator/app/api/v2/capabilities.py:189` |
| Pagination | Two incompatible shapes in concurrent use: chatbot_platform's `page`-based `PaginatedResponse[T]` vs admin_chat's `offset`/`limit` (or bare `limit` with neither page nor offset) | Should-fix | `chatbots.py:67` vs `chat_sessions.py:191` |
| Naming | RPC-style verbs mixed with REST nouns; two different creation patterns for the same resource | Should-fix | `agency.py:351` (`POST /chatbots/create`) vs `chatbots.py:26` (`POST /chatbots`) |
| Versioning | No documented policy anywhere in `docs/platform/*.md`. orchestrator is v2-only, chatbot_platform is v1-only, admin_chat has both with no stated split rationale | Should-fix | `admin_chat/app/api/v2/routes.py` |
| Auth | Auth dependencies are legitimately scoped (4 distinct ones for 4 caller types), not accidental duplication. One thing to verify, not necessarily fix: a capability with empty `required_roles` is invokable by *any* authenticated org member — confirm this is intended per-capability | Should-fix (verify) | `shared/fabric/contracts/capability.py:63` |
| Filtering | No shared query-param convention, but filtering is sparse platform-wide so the inconsistency is low-impact | Nice-to-have | — |

**Bottom line**: the capability fabric itself (orchestrator's `/api/v2/capabilities`) is
internally consistent and well-typed. The two older services (admin_chat, chatbot_platform)
predate that discipline and don't share it. Before external integrators build against all three,
error shape and rate limiting on the invoke surface are the two real blockers.

---

## 2. Security Review

Scope: JWT, permission enforcement, tenant isolation, audit chain, PHI boundaries, secret
management, capability permission spot-checks.

| Area | Finding | Severity | Location |
|---|---|---|---|
| Secret management | A single static, unrotatable Fernet key decrypts every tenant's connector secrets | Should-fix | `app/core/crypto.py:17-24` |
| PHI boundaries | Free-text capability inputs (e.g. `knowledge.answer`'s `question`) are audited verbatim — no PHI scrubbing exists in the audit redactor, which only strips credential-shaped keys | Should-fix | `host.py`'s `_redact()` |
| JWT refresh | Refreshed access tokens silently get `roles=[]` — a real functional bug (fails safe, but breaks the refresh flow) | Should-fix | `jwt_provider.py:364-386` |
| Tenant isolation | `resolve_connection_type()` is deliberately tenant-blind — a caller who already knows another tenant's connection UUID can learn its connector *type* only, nothing else | Accepted-gap | `adapters.py:55-68` |
| PHI enforcement | `requires_phi_access` is declarative-only, no enforcement point anywhere | Accepted-gap, documented elsewhere | `capability.py:86-90` |
| JWT algorithm/rotation/audit chain/tenant-scoped credentials | All verified sound by reading the actual implementation, not a docstring | **No-issue** | — |

**Bottom line**: the core authorization path (`CapabilityHost.invoke()`) is centralized and not
bypassable, even through composites — verified the revenue_integrity composite's inner calls
carry the *original caller's* context, not an elevated one. The audit chain is genuinely
hash-chained and tamper-evident, not just claimed to be. The three should-fix items (secret
rotation, PHI-aware redaction, refresh-token roles) are real and worth closing before scaled
healthcare use, but none of them is a currently-exploitable hole in what's shipped.

---

## 3. Documentation Review

Could a new engineer understand the platform in one day from what's written down?

1. **`docs/platform/README.md` is stale and Phase-2-blind.** Still titled "Phase 1 + Phase 1.5
   hardening," zero mentions of PHASE2.md, PHASE3-DATA-FABRIC.md, or any of the 6 capability
   packages. A newcomer following the stated entry point never learns Phase 2 exists.
2. **Confirmed doc/code drift in that same file**: its "Running and testing" section claims 143
   orchestrator tests; the real count today is 180 (`pytest --collect-only`, verified).
3. **ADRs (001-009) are coherent** — indexed, no gaps, no contradictions.
4. **PHASE2.md is appropriately layered** — a 2-paragraph orientation before the detail, not a
   wall of implementation.
5. **Zero of the 6 capability packages have a README.md.** Each has a real `pyproject.toml`
   description and rich docstrings, which serves someone already in the repo, but fails
   completely for anyone browsing the package directory on GitHub — a real gap given ADR-009's
   explicit external-developer/marketplace framing.
6. **No "add a new capability" walkthrough.** PHASE2.md §3 states the rules clearly in prose but
   there's no copy-pasteable scaffold.
7. **No TESTING.md/CONTRIBUTING.md** — how to run each package's tests or an E2E verification
   script is discoverable only by already knowing to look in `scripts/e2e_verify.py`.

**If only 3 things get fixed before 1.0**: (1) update `docs/platform/README.md` — fix the stale
count, add a Phase 2 pointer section; (2) a minimal README per capability package; (3) turn
PHASE2.md §3's rules into an actual onboarding scaffold.

---

## 4. Performance Review

Real measurements only, from a throwaway orchestrator instance (port 8793) — the live
:8700/:8001/:8400 instances were never touched.

| Metric | Value | How measured |
|---|---|---|
| Cold startup (process start → first `200` on `/health`) | **1.78s** | Timestamps around `uvicorn` launch + poll loop |
| Registry build, module import (one-time) | **0.62s** | `time.perf_counter()` around first `import app.fabric.registry` |
| Registry build, warm (`build_capability_registry()`) | **avg 13.5ms** (5.3–41.7ms over 5 runs) | In-process timing, 5 iterations |
| Capability count | 19 | `len(registry)` |
| Invocation latency — `data.schema`, no connection configured (real 503 `capability_unavailable` path: full auth + tenant resolution + connector attempt) | **55–175ms** (5 runs) | Real HTTP round trip |
| Memory (RSS), single worker shortly after startup | **128.3 MB** | `ps -o rss` |
| 20 concurrent invocations, single worker/tenant, unconfigured-connection path | **0.93s total** | Wall-clock |
| NATS/JetStream | **Not configured for this orchestrator** — no `NATS_URL` in `.env`; startup log confirms "Event bus: logging only." A NATS listener does exist on the host (port 4222), likely serving another component, but this service isn't pointed at it. No throughput number reported — nothing is running to measure | `.env` grep, startup log, `ss -tln` |
| Postgres pool | `DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=10` (defaults, not overridden) — up to 15 concurrent DB connections per orchestrator process | `app/core/config.py`/`database.py` |
| Concurrent-tenant load testing | **Not done.** The 20-request test above is single-tenant on a fast-fail path. No multi-tenant or sustained-load test was run — tenant isolation is architectural (verified in the Security review), not load-verified | — |

**Bottom line**: nothing here is alarming for a platform at this stage — startup and registry
build are both sub-2-second, memory footprint is modest, and the unconfigured-connection path
(which still exercises the full auth/tenant-resolution stack) responds in well under 200ms. The
two real gaps are that NATS is dormant in this environment (event bus silently degrades to
logging-only, which is by design but worth confirming is intentional for whatever environment
ships to production) and that nothing has been tested under real concurrent-tenant load —
architecture supports it, nothing has proven it yet.

---

## 5. Capability, Package, and Naming Review

*(mine — full context from building all 19 capabilities across 6 packages this session; package
boundaries verified by direct grep, not recalled)*

### 5.1 Capability review

**The one clear should-merge-or-deprecate candidate**: `research.query`/`research.schema` and
`knowledge.answer` are genuine duplicates, not just similarly-named. Both wrap the *exact same*
upstream call (chatbot_platform's `documents` connection, `POST /api/v1/chat/{slug}`) — verified
by reading both packages' `upstream.py` files this session. `knowledge.answer` is the strictly
more complete contract (typed citations, grounding flag, confidence level, multi-turn
continuation) that `research.query`'s generic `ConnectorCapability` projection drops into an
untyped shape. This is architecturally identical to the already-acknowledged
`claimify.vet_claim` → `claims.validate` transition (PHASE2.md §2: "when the claims family
reaches stable, `claimify.vet_claim` gains `deprecated_since`/`replaced_by`"). Recommend the same
treatment for `research.query` → `knowledge.answer` once `knowledge.*` reaches `stable`.
`research.schema` (corpus identity) has no `knowledge.*` equivalent yet and can stay as-is or get
a `knowledge.schema` alias later.

**`claimify.vet_claim`**: confirmed still the one legacy brand-named namespace (vs. every other
capability's domain-noun namespace) — already tracked as an intentional, in-progress
deprecation, not a new finding, just confirming the plan is still coherent.

**claims.* fragmentation — a real design question, not a defect**: 5 of the 7 `claims.*`
capabilities (`validate`, `price_integrity`, `eligibility`, `drug_safety`, `anomaly`) all wrap one
upstream call with a different `checks` filter and interpretation lens, sharing identical RBAC
(`org_admin`) today. That's 5 OpenAPI schemas / 5 SDK methods / 5 docs entries for what is, under
the hood, one parameterized call. Argument for keeping them split: independent future versioning
per check type, and SDK ergonomics (a caller wanting only drug-safety shouldn't need to know a
`checks` filter param exists). Argument for merging: there's no differentiated access control or
SLA between them today, so the split is speculative granularity paid for up front. Recommend:
**do not force a merge for 1.0** — splitting a merged capability later is a breaking change,
deferring a merge is not — but this should be a conscious decision, not an accident of how the
first increment happened to be built.

**Naming polish**: `claims.anomaly`'s name is vaguer than its siblings (`price_integrity`,
`drug_safety`, `eligibility` all name their specific check domain; "anomaly" alone doesn't say
"billing/fraud pattern anomaly"). Low-severity.

**Role-gating inconsistency across old vs. new capabilities**: the four pre-Phase-2
connector-backed capabilities (`data.query`, `data.query_dhis2`, `data.query_rest_api`,
`research.query`, and their `data.schema*`/`research.schema` siblings) all have
`required_roles=[]` — any authenticated org member. Every Phase-2-added capability requires at
least `org_viewer` (`reporting.render`) or `org_admin` (everything else). A capability returning
a tenant's structured data with no role floor sitting next to one requiring `org_admin` for
similar-sensitivity data is a real inconsistency a customer would notice. (Cross-references the
API review's own auth finding — same underlying gap, viewed from the catalogue side rather than
the route side.) Should-fix-before-1.0.

### 5.2 Package review

**Boundary check — clean.** Grepped all 6 packages under `services/ai/capabilities/` for `from
app.*`/`import app.*` and for any cross-package import (`hiva_X` importing `hiva_Y`): **zero
hits** in both cases. ADR-008's rule (capability packages import only `shared.fabric`, pydantic,
httpx, and their own code) is actually being followed, not just documented.

**Two of six packages contribute nothing to the runtime catalogue by design**: `hiva_cdi` and
`hiva_ontology` are protocol-only (zero capabilities registered), proven inert by dedicated tests
in each case. Worth stating explicitly in any external-facing package listing so it reads as
intentional scope, not as broken/incomplete packages.

**Minor package-naming inconsistency**: `hiva_claims_intelligence`'s distribution name carries an
extra `_intelligence` suffix its capability namespace (`claims.*`) doesn't have. Every other
package matches its namespace exactly: `hiva_revenue_integrity`↔`revenue_integrity.*`,
`hiva_knowledge`↔`knowledge.*`, `hiva_reporting`↔`reporting.*`, `hiva_cdi`↔(no namespace, by
design), `hiva_ontology`↔(no namespace yet, by design). Cosmetic; low priority given renaming a
published distribution is itself a breaking change.

### 5.3 Naming review

Dotted `namespace.action` convention is followed consistently by every capability except
`claimify.vet_claim` (already tracked).

**No documented rule for when a new data source gets a namespace-suffix vs. its own top-level
namespace.** DHIS2 got a suffix under `data.*` (`data.query_dhis2`) with the stated reasoning
"it's a genuinely different question surface" (`registry.py`'s own docstring) — but by that exact
reasoning, documents/RAG is *also* a genuinely different question surface, and it got a full
separate namespace (`research.*`, and now also `knowledge.*`) instead of `data.query_documents`.
Two sources that both qualify as "different question surface" were handled two different ways,
with no written rule distinguishing when each applies. Recommend adding an explicit rule to
PHASE2.md §2 before external developers start naming their own capabilities against an unstated
convention.

Capability `title` fields are consistently imperative-verb-phrase style across all 19 — no
casing/style issue found.

---

## 6. Cross-cutting priority list

Pulling every **blocker** and **should-fix** from all sections into one ranked list:

| # | Finding | Severity | Section |
|---|---|---|---|
| 1 | No shared error contract outside the capability API; 226 raw `HTTPException` sites | Blocker | API |
| 2 | Capability invoke surface has zero rate limiting | Blocker | API |
| 3 | Single unrotatable Fernet key for all tenants' connector secrets | Should-fix | Security |
| 4 | Free-text capability inputs audited verbatim, no PHI scrubbing | Should-fix | Security |
| 5 | JWT refresh silently drops roles | Should-fix | Security |
| 6 | `research.query`/`knowledge.answer` are genuine duplicates | Should-fix | Capability |
| 7 | Role-gating inconsistent between pre- and post-Phase-2 capabilities | Should-fix | Capability/API |
| 8 | Pagination: two incompatible shapes across services | Should-fix | API |
| 9 | `docs/platform/README.md` stale and doesn't mention Phase 2 at all | Should-fix | Docs |
| 10 | No capability package has a README | Should-fix | Docs |
| 11 | API naming: RPC verbs mixed with REST nouns; no versioning policy | Should-fix | API |
| 12 | No documented rule for namespace-suffix vs. new-namespace | Should-fix | Naming |
| 13 | NATS not configured in this environment — event bus silently degrades to logging-only | Should-verify (confirm intentional for prod) | Performance |

Nothing found rises above "should-fix before scaled/external use" except items 1-2, which are
genuinely launch-blocking for a platform accepting third-party integrators. Nothing found is a
currently-exploitable security hole — every security finding is a hardening gap, not a live
vulnerability. Real measurements (startup, registry build, memory, invocation latency) are all
healthy for a platform at this stage; the only open performance question is concurrent-tenant
load, which is architecturally supported but not yet proven under test.

---

## 7. Blocker fixes (2026-07-31)

Both blockers were fixed and verified before committing, per the user's explicit direction.

### 7.1 Shared error contract (finding #1)

Rewriting all 226 raw `HTTPException` call sites was rejected as the fix — too large a diff, and
many sites live inside files carrying pre-existing uncommitted in-flight work (the vetting layer,
`rag_engine.py`, etc.) that this codebase's working rules say not to touch without a narrow,
explicit exception. Instead: new `shared/middleware/error_handling.py::register_error_handlers()`
— one global FastAPI exception handler per app that normalizes every response into the same
`{"code", "message", "details"}` shape orchestrator's capability API already uses
(`_http_error()`), without touching any existing route's `raise HTTPException(...)` call. A
`detail` that's already the typed shape passes through unchanged; a plain string (every
pre-existing site) gets wrapped with a code derived from the HTTP status.

Registered in all three services: `chatbot_platform/main.py` and `orchestrator/app/main.py`
(both clean files), and `admin_chat/main.py` — which **is** in-flight (carries an uncommitted
`RequestValidationError` handler added in an earlier session). Given the user's own precedent
this session (the JWT timezone fix: a direct "this is a blocker, fix it" instruction was treated
as authorization for a narrowly-scoped, verified-isolated edit to an in-flight file), the same
treatment was applied here: the addition sits immediately after the existing hunk, `git diff`
confirmed the pre-existing lines are byte-for-byte untouched, and the two handlers coexist
correctly (FastAPI/Starlette resolve by exception-type MRO, not registration order, so the
existing `RequestValidationError` handler still fires first for its own type).

**Verified**: all three services' modules import cleanly. Regression testing per service, each
compared against its own pre-existing baseline (not just "tests pass," since these files carry
real pre-existing pipeline gaps — verified via `git stash` before/after comparison where a
service's raw pass count wasn't self-evidently a baseline):
- orchestrator: 183/183 (was 180; +3 new rate-limit tests, see 7.2)
- chatbot_platform: 125 passed, 2 pre-existing failures (SQLite/Postgres `INET` type
  incompatibility, a stale config default) — identical to the pre-change baseline
- admin_chat: 503 passed, 36 pre-existing failures, 13 pre-existing errors — **identical count**
  to the pre-change baseline, confirmed by literally stashing the change and re-running

### 7.2 Rate limiting on the capability invoke surface (finding #2)

New `shared/middleware/rate_limiting.py` — a simple in-memory token-bucket (`TokenBucket`,
`RateLimiter`), the same algorithm chatbot_platform's own `rate_limiter.py` already uses in
production, generalized into a shared module (chatbot_platform's and admin_chat's existing
limiters are untouched — neither was broken). Wired into
`orchestrator/app/api/v2/capabilities.py`'s `POST /{name}/invoke` — the exact route the API
review flagged — keyed **per `(tenant_id, capability_name)`**, not per-IP: a runaway or malicious
tenant is bounded per capability rather than able to spread load across capability names to
dodge one shared quota, and one noisy capability doesn't burn a tenant's whole budget for every
other one. Configurable via new settings (`CAPABILITY_INVOKE_RATE_LIMIT_PER_MINUTE=60`,
`CAPABILITY_INVOKE_RATE_LIMIT_BURST=20` defaults) in `orchestrator/app/core/config.py` (a clean
file, no in-flight concerns).

Explicitly documented as in-memory/single-process — an honest approximation, not a hard
guarantee, once the service runs multiple workers/replicas (each keeps its own buckets); a
cross-process limit would need a shared store (Redis), out of scope for this fix.

**Verified three ways**: (1) 6 unit tests of the token-bucket mechanics itself
(`shared/tests/test_rate_limiting.py` — burst exhaustion, real time-based refill, per-key
independence, bounded memory under many keys); (2) 3 tests exercising the actual
`_enforce_invoke_rate_limit()` function the route calls, against the real process-wide singleton
(`orchestrator/tests/test_capability_invoke_rate_limit.py` — burst allowed, burst+1 raises a 429
with the typed shape, limits are scoped independently per tenant and per capability); (3) a real
HTTP round-trip against a throwaway orchestrator instance: with `burst=1`, the first invoke
returned the expected `503 capability_unavailable` (no connection configured — the pre-existing,
correct behavior for this fixture) and the immediately-following second invoke returned a real
`429 {"code": "rate_limited", ...}` over the wire. (An earlier attempt with a very generous
refill rate — 100 tokens/sec — never tripped across 25 requests because real request latency let
tokens refill as fast as they were consumed; that was a test-design artifact, not a bug — the
`burst=1` run isolated and confirmed the mechanism directly.)

**Full regression after both fixes**: orchestrator 183/183, all 6 capability packages 82/82,
shared/tests 184/184 (excluding two pre-existing environment-dependency collection failures
unrelated to this session — missing `qdrant_client`/`botocore` packages), chatbot_platform and
admin_chat at their pre-existing baselines exactly. Zero regressions anywhere.
