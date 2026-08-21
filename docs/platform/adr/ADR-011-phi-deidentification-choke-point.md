# ADR-011 — PHI de-identification wraps `Connector`, not `ConnectorCapability`

**Status:** Accepted (Phase 5 — Hivadox enablement)

## Context

Structured query results (`data.query`, `data.query_fhir`, `data.query_dhis2`,
`data.query_rest_api`) can carry PHI: the tenant's own connected database, FHIR server, or REST
API is queried with a natural-language question the LLM translates, and the columns that come
back are whatever the live schema returns — not a fixed, pre-approved set. There is no existing
structural safeguard against a direct or quasi identifier passing straight through to the caller.

The obvious first design — insert a transform inside `ConnectorCapability.execute()`
(`app/fabric/connector_capability.py`) — was rejected after reading the actual call graph.
`ConnectorCapability` is only reached by the capability API (`POST
/api/v2/capabilities/{name}/invoke`) and workflow composition. The conversational graph — the
platform's primary, highest-volume surface — never goes through it: `data_agent_node`/
`research_agent_node` (`app/graph/nodes/_shared_query_agent.py`) call `QueryDataTool.call()`
(`app/tools/registry.py`), which invokes `connector.query(...)` directly, with zero shared code
with `ConnectorCapability`. A transform placed only in `ConnectorCapability` would have protected
direct API and workflow callers while leaving every ordinary chat conversation completely
unprotected — worse than no safeguard, because it would look covered without being covered.

Both call paths obtain their connector instance from the same place:
`ConnectorRegistry`, built by `build_default_connector_registry()`
(`app/tools/registry.py`). `ConnectorCapability`, `SchemaCapability`, and `QueryDataTool` all
call `registry.get(type)`/`registry.default()` — none of them construct a connector directly.

## Decision

De-identification is enforced by a `PhiRedactingConnector`
(`app/tools/connectors/phi_redacting.py`) implementing the existing `Connector` Protocol
(`app/tools/connectors/base.py`) and wrapping a real connector instance, registered **in place
of** the raw connector inside `build_default_connector_registry()`. This is the same "wrap, don't
rewrite" pattern ADR-002 already established one layer up (`Capability` wraps `Connector`) —
applied here one layer lower, at the one place both call paths are structurally unable to bypass.

It lives under `app/tools/connectors/`, not `app/fabric/`, because `app/tools/registry.py` (which
constructs and wraps it) must import it — and `app/fabric/__init__.py` documents a hard one-way
rule: nothing in `app/fabric/` is ever imported by `app/tools/**` or `app/graph/**`. Classification
storage and crypto (§A.1–A.2 of the build plan) live under `app/core/` for the same reason: both
`app/tools/connectors/phi_redacting.py` and the classification capabilities in `app/fabric/` need
to reach them, and `app/core/` is the one layer both sides are already allowed to depend on.

Wrapped: `universal_sql`, `dhis2`, `fhir`, `rest_api` — every connector whose `data` is structured
rows from a live schema.

**Not wrapped, deliberately:**
- `documents` — `research.query`'s answers are retrieval-augmented generation over unstructured
  document text. Column-level classification doesn't apply; de-identifying free-text RAG output is
  a separate, harder problem (real NER, not schema-driven classification) and is out of scope for
  this decision.
- `pubmed` — public medical literature, no tenant PHI.
- `reporting` — renders already-answered content into PDF/PPTX/CSV; whatever it renders has
  already passed through (or bypassed) this layer upstream.

Two distinct leak surfaces are handled, not one:
- **`result.data`** (structured rows) — column-level transform, keyed by a per-tenant,
  human-confirmed classification (`phi_column_classifications`, `app/core/phi_policy.py`). A
  column with no confirmed classification falls back to the same name-heuristic
  `data.suggest_phi_classification` uses (`suggest_column_policy()`, `app/core/phi_taxonomy.py`)
  — deliberately the identical function, so suggestion and enforcement can never drift. **Stated
  precisely, not overclaimed:** this means "fail closed" here is narrower than "every unclassified
  column is protected." It is "every *confirmed* column is protected, and every unclassified
  column whose *name* matches a known identifier shape is also protected." A column that is
  neither confirmed nor name-heuristic-matched (e.g. `x7` holding NINs) passes through unprotected
  — a real, disclosed gap in the Consequences section below, not a silent one. Closing it fully
  would require either mandatory human review of every column before a connection is usable, or
  real value-level PHI detection; both are explicitly out of scope for this increment.
- **`result.answer`/`result.explanation`** — an LLM-narrated string, already composed upstream
  (e.g. admin_chat's NL2SQL engine) before the orchestrator receives it, and written verbatim into
  the chat reply by `_shared_query_agent.py`. Column-level transformation of `data` does nothing
  to a narrative sentence. Handled by: (1) literal substring-replacement of every raw value that
  was transformed in `data` with its transformed replacement (same token for a pseudonymized
  value, same generalized string for a generalized one), and (2) a regex backstop
  (`redact_free_text`, `app/core/phi_transforms.py`) extending `chatbot_platform/app/services/
  validation_service.py`'s existing `PII_PATTERNS` (Nigerian phone, NIN/BVN, email) with an
  ISO-date pattern — applied to every narrative unconditionally, not only when a substitution
  occurred, so PII typed into a narrative that never appeared as a `data` column value is still
  caught.
- **Cross-entity ambiguity, resolved conservatively.** A connector result's rows carry no
  per-table provenance (confirmed directly in `universal_sql`'s pipeline — a multi-table JOIN's
  result is plain `list[dict]`, column name only), so a classification stored per-entity is merged
  to one policy per column name per connection, taking the most protective classification found
  across every entity (`app/core/phi_policy.py`'s `_SEVERITY` ordering). Over-protective, never
  under-protective, when true provenance is unknowable.

## Consequences

**Gained.** One structural choke point covers every current and future caller of a structured
connector — capability API, workflow composition, and the conversational graph — without touching
`ConnectorCapability.execute()`, `QueryDataTool.call()`, or any graph node. A future connector type
is covered automatically as long as it's registered through the same factory.

**Given up, stated explicitly rather than hidden:**
- **A column that is neither confirmed nor name-heuristic-matched is unprotected.** See the
  `result.data` bullet above — this is the single most important limitation of this decision and
  is repeated here so it cannot be missed by only reading the Decision section.
- **LLM paraphrase is not caught.** Substring-replace only matches the exact value that appeared
  in `data`; a narrated "March 3rd, 1990" won't match a stored "1990-03-03". No PHI-grade NER
  exists anywhere in this stack today (`hiva_cdi`'s medspacy pipeline is a clinical-concept/ConText
  extractor, not a PERSON/DATE recognizer) — closing this gap is a real, separate future increment,
  not silently assumed solved by this decision.
- **`research.query` (documents/RAG) carries no de-identification from this decision.** If Hivadox
  or any tenant uploads documents containing patient-identifying free text, this ADR does not
  protect it.
- **Pre-existing plaintext PHI possibly already stored in `messages.content`.** Chat replies
  narrated before this decision shipped may already contain PHI, persisted verbatim in the
  orchestrator's own conversation history (`app/models/conversation.py`, plain JSONB, no
  encryption). This decision closes the leak going forward only. Historical remediation
  (backfill/redact/purge of existing rows) was explicitly considered and deferred — a deliberate
  scope decision, not an oversight — pending a separate, explicitly-scoped effort.

## Revisit when

- A PHI-grade NER/redaction capability becomes available in this stack, to close the paraphrase
  gap and extend coverage to `research.query`.
- Historical `messages.content` remediation is explicitly prioritized.
- A new connector type is added — confirm at registration time whether it belongs in the wrapped
  set above, rather than assuming coverage is automatic for a categorically different data shape
  (e.g. a connector whose `data` is itself unstructured text).

## Update (2026-08-04) — real Vault Transit-backed key wrapping

`app/core/phi_crypto.py`'s key-wrapping KEK originally shipped local-fallback only (HKDF from
`PHI_MASTER_ENCRYPTION_KEY`), by explicit decision, with Vault threaded through the constructor but
raising `NotImplementedError`. Vault was already running in this environment (unsealed, Transit
engine enabled) — wired for real: a new least-privilege AppRole (`hiva-orchestrator-phi`), scoped by
its own Vault policy to `transit/{keys,encrypt,decrypt}/hiva-phi-*` only (no access to
chatbot_platform's `hiva-org-*` connection-credential keys, `hiva-jwt-signing`, or any other secrets
engine). Each tenant gets its own named transit key (`hiva-phi-<tenant_id>`), mirroring
`CredentialCrypto._vault_wrap`'s exact per-org pattern.

**Both modes coexist permanently, not just during a migration window.** `unwrap_dek`/
`unwrap_hmac_key` dispatch on the wrapped value's own `"vault:"` prefix, not on which mode is
currently configured — a tenant key wrapped before Vault was wired stays readable forever.
`PhiCrypto.__init__` keeps `master_key_b64` available even when `vault_client` is also given,
specifically so that local-branch dispatch keeps working (a real bug caught before shipping: the
original constructor dropped `master_key_b64` entirely whenever a `vault_client` was passed, which
would have broken every pre-Vault tenant key the moment Vault was configured — see
`test_phi_crypto_vault.py::test_dual_mode_still_unwraps_a_locally_wrapped_key_when_vault_is_also_configured`).

New shared module: `shared/auth/vault_transit_client.py` (`VaultTransitClient`) — generic
AppRole-authenticated Transit encrypt/decrypt, split out from the existing, JWT-signing-specific
`vault_transit_signer.py` rather than generalizing that class. Tested against the real, live Vault
instance in this environment (`tests/test_phi_crypto_vault.py`), including a real cross-tenant
isolation proof (tenant A's wrapped key genuinely fails to decrypt under tenant B's transit key, not
just asserted by code inspection).

## Update (2026-08-06) — Groq is BAA-covered; a sweep found and fixed several places that sent raw data to it anyway

**Groq (the shared LLM provider chain's primary provider — `shared/llm/client.py`, confirmed by
direct `.env.llm` inspection: `OPENROUTER_API_KEY`/`OPENROUTER_BASE_URL=https://api.groq.com/openai/v1`)
is confirmed BAA-covered as of 2026-07.** Prior code comments in `report_classification.py` and
`data_uploads.py` asserting the opposite were stale and have been corrected. See
`BACKEND_AUDIT.md` §1.7 for the same reference.

This does not make the rest of this ADR's own disclosed gaps (above) moot — a follow-up sweep,
prompted by the original `report_classification.py` finding, found the SAME shape of bug (raw,
unclassified data reaching an LLM before this ADR's transform ever ran) in several more places this
ADR's wrapping strategy structurally cannot reach, because they compose their own narration
*inside* a connector's `query()`, before `PhiRedactingConnector` (this ADR's choke point) ever sees
the result:

- **Fixed**: `report_classification.py` (upload-time report-type/label suggestion), `fhir.py`,
  `rest_api.py` (both narrate an answer from freshly-fetched live data before the wrapper runs) —
  all now redact non-passthrough columns before the prompt is built, reusing this ADR's own policy
  resolution (`app/core/phi_policy.py`) rather than a separate mechanism.
- **Mitigated (stopgap, not full parity)**: admin_chat's `universal_nl2sql.py::_narrate()` and
  `intelligence.py::_generate_groq()` — a sibling service with no ADR-011 equivalent of its own.
  Ported a name-heuristic column masker there; it fails *open* on unrecognized columns (the
  opposite of this ADR's fail-closed default), a deliberate, disclosed tradeoff for that service's
  query shape.
- **Open, not yet fixed**: `collaboration.clinical_specialist_opinion` (`app/fabric/collaboration.py`)
  takes a `clinical_note` free-text field as direct capability input and sends it to Groq with zero
  redaction of any kind — not even the regex backstop other paths get. This is the exact gap this
  ADR's own Consequences section already named ("No PHI-grade NER exists anywhere in this stack
  today") — confirmed still true: `hiva_cdi`'s only real `ClinicalNlpEngine`
  (`OpenMedContextNlpEngine`) loads two OpenMed models (`disease_detection_superclinical`, a
  drug/chemical detector) plus medspacy's ConText for negation/temporality — real clinical-concept
  extraction, but neither model detects PERSON/DATE/contact-info entities, so it cannot be
  repurposed for de-identification as-is. Fix approach under active discussion as of this update;
  not yet implemented.
- `CapabilityHost._record_invoked()`'s audit-log redaction (`app/fabric/host.py`) has the same
  "regex backstop only, names in prose pass through" limitation, applied to whatever payload a
  capability call carries — including `clinical_note`, permanently, on Contabo (non-BAA
  infrastructure), since `audit_events` is append-only. Also under discussion, separately from the
  Groq-call fix above — the storage question and the outbound-call question have different fixes
  and are being tracked as two problems, not one.

## Update (2026-08-06, later same day) — `clinical_note` gap: audit storage and regex backstop closed; real de-identification scoped as a follow-up, not implemented

Both open items from the update above are resolved for now, at the level each genuinely warrants:

- **Audit storage** (`app/fabric/host.py::_redact`): `CapabilityPermissions.requires_phi_access`
  (previously descriptive-only) now changes what `_record_invoked` persists. For a
  `requires_phi_access=True` capability, any STRING payload value longer than 200 chars (a
  note-shaped paragraph, not a token/id/short code) is replaced with `{length, sha256}` instead of
  the regex-scrubbed-but-still-raw text — `audit_events` (Contabo, append-only, non-BAA) no longer
  ever holds the actual clinical narrative, only enough to prove invocation occurred and, if the
  original text is available elsewhere, that a specific text was submitted. Deliberately
  length-gated, not applied to every string on a PHI-touching capability — a reidentify token or a
  dataset id is short, structured, and already-safe; blanket-hashing those would have destroyed
  real audit value (which token was reidentified, by whom) that was never the problem. Set
  `requires_phi_access=True` on all three `collaboration.*` capabilities
  (`clinical_specialist_opinion`, `revenue_specialist_opinion`, `synthesize_opinions`) — none had it
  before, a real gap independent of the storage fix itself.
- **Outbound Groq call** (`app/fabric/collaboration.py::ClinicalSpecialistOpinionCapability`): now
  runs `clinical_note` through `redact_free_text` (the same Layer 2 regex backstop everywhere else
  in this ADR uses) before it reaches the prompt. Also added an explicit warning to the field's own
  description (`clinical_note: str = Field(..., description=...)`) — this platform's own
  capability-descriptor-driven UI pattern means this is real, backend-actionable guidance at the
  point of entry, not just a code comment; whether an actual rendered UI surfaces it was not
  verified in this pass (no frontend codebase was in scope/reachable to confirm).
- **Real local NER de-identification — NOT implemented, deliberately scoped as its own follow-up.**
  Reusing `hiva_cdi`'s existing `OpenMedContextNlpEngine` isn't possible as-is (see the update
  above — its two OpenMed models detect DISEASE/CHEM entities, not PERSON/DATE/contact-info).
  Closing this properly needs: (1) selecting a PERSON/DATE/contact-info-capable model — either a
  general-purpose NER (e.g. spaCy's `en_core_web_sm`, not currently installed — the engine
  deliberately runs `spacy.blank("en")` with no downloaded language model today) or a clinical-
  de-identification-specific model (e.g. an i2b2-trained de-id model — likely the better domain fit
  but a bigger lift), (2) a real accuracy evaluation specific to this platform's actual note shape
  (Nigerian names, mixed English/local-language clinical text) — not inherited from any existing
  model's own evaluation, which was for a different task on different corpora, and (3) an honest,
  disclosed miss-rate once measured, consistent with this codebase's own stated standard (PHASE2.md
  §5: nothing ships pretending to be more complete than it is). Not started.

## Update (2026-08-07) — `insight.generate_findings` token-echo: not a disclosure risk, but an unresolved-token UX gap, open

Found while designing the Hivadox Home Dashboard's insight cards (`app/api/v2/analytics.py`,
dashboard work). Not a new capability — `app/fabric/insight.py`'s existing `GenerateFindingsCapability`
(`insight.executive_briefing` workflow) already has this shape today.

- **Not a disclosure risk.** `GenerateFindingsCapability._generate` (`app/fabric/insight.py:257-278`)
  sends up to 50 sample rows straight from `structured_dataset_rows` to the LLM — rows that were
  already de-identified at write time (this ADR's whole point). Any `provider_identifier` column in
  that sample is already a `phi_tok_...` string, never a raw name — the LLM structurally cannot see
  or echo a raw value here, the same guarantee every other read of this table gets.
- **Findings are never hidden or suppressed either way.** `execute()` returns whatever the LLM
  produces (or raises `CapabilityExecutionFailed` on a hard failure, surfaced as an error, not a
  silent drop) — there is no filtering step that would hide a finding because its narrative happens
  to mention a token. Confirmed by reading the full method: no such check exists.
- **The open gap is narrower and purely cosmetic: an unresolved token can render as literal
  `phi_tok_...` text in a finding's `narrative` string, with no way for a caller to resolve it.**
  `data.resolve_provider_names` (`app/fabric/phi_resolve_provider_names.py`) is a structured API —
  it takes an explicit `{dataset_id, column_name, tokens[]}` triple and refuses anything not
  classified `provider_identifier` for that exact column. It does not, and structurally cannot as
  written, scan an arbitrary prose string for `phi_tok_`-shaped substrings. `GenerateFindingsOutput`
  (`Finding.narrative`, same file) carries no field identifying *which* column(s) a given narrative
  drew on, so even a frontend that wanted to attempt resolution has no structured signal telling it
  a token is present, let alone which column it came from. Net effect: if the LLM's narrative happens
  to restate an identifier, it stays as an unreadable raw token in the UI — not a security problem
  (nothing sensitive is exposed; the token is already meaningless without the ticket/resolver
  round-trip), just unreadable output.
- **Not yet fixed.** Two directions were sketched, neither implemented nor decided between: (1) have
  the capability post-process its own output — it already knows this dataset's `provider_identifier`
  columns, so it could scan `narrative` for `phi_tok_` substrings it recognizes and emit a
  structured `referenced_tokens: [{column_name, token}]` list alongside each finding, giving the
  frontend something concrete to resolve; or (2) instruct the LLM (via `_FINDINGS_SYSTEM_PROMPT`) to
  refer to entities generically ("the highest-volume clinician") rather than restating an identifier
  token at all, sidestepping the need to resolve anything mid-sentence. Tracked here as a disclosed,
  deferred UX gap, not forgotten.

## Update (2026-08-07, later same day) — numeric-UNCLASSIFIED columns now pass through; this widens, not introduces, small-cell disclosure exposure

Found and fixed while building the Hivadox Home Dashboard (`app/api/v2/dashboard.py`): every
unrecognized *numeric* column (`documentation_minutes`, `penta3_coverage_pct`, `rvu_per_encounter` —
realistically, most metric names an uploaded operational file would actually use) was hitting the
same fail-closed `UNCLASSIFIED` -> `PSEUDONYMIZE` default this ADR's earlier (2026-08-06) update
covers for *text* columns — except for a numeric column, that default doesn't just over-protect, it
makes the value permanently useless: a metric value stored as `phi_tok_...` can never again be
aggregated, charted, or compared. Confirmed directly against `suggest_column_policy()` before
touching anything.

- **Fix, deliberately narrow.** `app/api/v2/data_uploads.py`'s upload handler now overrides a
  column's suggested policy to `NON_IDENTIFYING`/`PASSTHROUGH` when — and only when — its
  classification came back `UNCLASSIFIED` (matched no hint at all) *and* its inferred type is
  numeric. `suggest_column_policy()` itself is untouched: `PhiRedactingConnector`'s live-connector
  enforcement (DHIS2/FHIR/REST) still gets the fully fail-closed function, unaffected. A numeric
  column that already resolved to a real classification via a positive hint match — "age" is the
  standing example, `QUASI_IDENTIFIER`/`GENERALIZE_AGE` — never reaches this override; it isn't
  `UNCLASSIFIED` to begin with. Verified as an explicit boundary test, not just asserted:
  `tests/test_data_uploads.py::test_quasi_identifier_numeric_column_is_not_swept_into_the_unclassified_override`
  uploads `age=95` alongside an unrecognized numeric column in the same file and confirms `age`
  still generalizes (`"90+"`, `generalize_age`'s real transform, not passthrough) while its sibling
  does not.
- **This is a real widening of small-cell disclosure exposure, not a new, unrelated risk — flagged
  explicitly rather than treated as a clean fix.** Small-cell disclosure (a low count/value for a
  small peer group re-identifying someone by context — department, period — even with no name
  attached) already existed for this pipeline's *pre-existing* `NON_IDENTIFYING` allowlist
  (`cost`, `amount`, `admission_cost`, `count`, `quantity`, `status`) — those were passthrough
  before this change too. What changes is the surface: previously only those six specific,
  mostly-pre-aggregated-sounding column names carried that exposure; now *any* unrecognized numeric
  column does, including genuinely low-denominator per-row metrics (a single clinician's single
  documentation-time reading in a small department, a single ward's single indicator value). The
  Hivadox dashboard's own `app/core/dashboard_analytics.py::MIN_PEER_GROUP_SIZE` (currently 5) is a
  **partial, serving-layer-only** mitigation — it refuses to surface an outlier from a peer group
  smaller than 5, but does nothing for the data at rest: the same small-group value is still
  readable verbatim via `GET /api/v2/data/uploads/{id}` (`sample_rows`) and any other future direct
  read of `structured_dataset_rows`, regardless of how the dashboard's own outlier logic behaves.
- **Searched for prior art before deciding how to handle the widened exposure above, and found none
  that actually works — tracked as its own standalone deferred item, not a footnote here: see the
  "admin_chat's referenced small-cell suppression does not exist" update below.**
- **Not fixed here — deliberately out of scope for a dashboard build.** Real small-cell disclosure
  control (e.g. k-anonymity thresholds enforced at write time, complementary suppression across
  related aggregates) is a materially bigger feature than this task, and touches the same
  fail-closed-by-default philosophy this whole ADR is about — it needs its own design discussion,
  not a fold-in here. Tracked as a disclosed, deferred gap, cross-referenced to this update rather
  than opened as an unrelated new finding.

## Update (2026-08-07, standalone item) — admin_chat's referenced small-cell suppression does not exist

Deferred item, tracked in its own right — not a footnote of the numeric-UNCLASSIFIED-passthrough
update immediately above, though it's what that update leaned on to characterize the widened risk
as "no existing mitigation to fall back on," and is worth reading together with it.

**`admin_chat/mcp_server/server.py` references `app/services/privacy_service.py`, which doesn't
exist — a dead code path, but one that confirms no working small-cell suppression exists anywhere
in the platform today, beyond Task 3's own `MIN_PEER_GROUP_SIZE` guard.**

- `server.py:23` imports `from app.services.privacy_service import privacy_service`.
- `server.py:375-376` calls `results = privacy_service.apply_small_cell_suppression(results)` —
  the comment directly above it reads `# STEP 1: Apply small cell suppression (privacy compliance)`,
  i.e. this was written with real intent, not a stray reference.
- `app/services/privacy_service.py` does not exist anywhere under `admin_chat` — confirmed by a
  direct filesystem check (`find`/`ls`), not just a text search coming up empty. Nothing else in
  the tree defines a `privacy_service` module or a `PrivacyService`/`apply_small_cell_suppression`
  symbol either.
- Consequence: this specific code path in `mcp_server/server.py` would raise `ImportError` the
  moment it's actually exercised. Whether that path is currently reachable in production traffic
  wasn't determined here (out of scope for this pass) — but reachable or not, the suppression logic
  it's meant to provide does not exist to run.
- **Net effect for the platform as a whole:** searched specifically for this because the
  numeric-UNCLASSIFIED-passthrough change (update above) widens exactly the kind of exposure small-
  cell suppression is meant to catch. There is no other candidate anywhere in this codebase. The
  orchestrator's own `app/core/dashboard_analytics.py::MIN_PEER_GROUP_SIZE` (currently 5) is,
  today, the *only* real mitigation for this risk class in the entire platform — and it is a
  narrow, serving-layer-only guard on one dashboard endpoint's outlier list, not protection for data
  at rest or any other read path (`GET /api/v2/data/uploads/{id}` still returns small-group values
  verbatim, for one).
- **Not fixed here.** Reviving or rebuilding `privacy_service.apply_small_cell_suppression` for
  `admin_chat`, and/or building real write-time small-cell protection for the orchestrator's
  structured-dataset pipeline, are two separate, real pieces of work — neither started. Tracked
  here as its own item precisely so it doesn't get lost as a side detail of the dashboard build that
  happened to surface it.

## Update (2026-08-08) — `PhiRedactingConnector`'s re-check now sources a dataset's OWN confirmed
classification, not an always-empty connection-keyed table

Found while live-verifying the chat-routing fix (`_hinted_upload_dataset`, same day, earlier
update): once `data.query_uploads` correctly received a real `dataset_id`, a plain numeric column
(`documentation_minutes`, protected by the 2026-08-06 numeric-`UNCLASSIFIED`-passthrough override
above) came back through chat as a `phi_tok_...` token — a value already safely stored PASSTHROUGH
in `structured_dataset_rows` was being re-tokenized on every read.

- **Root cause.** `PhiRedactingConnector.query()`'s defense-in-depth re-check (this ADR's whole
  reason to exist) resolves its `confirmed_policy` via `load_connection_policy`, which reads
  `phi_column_classifications` — a table keyed by real `connections.connection_id`. `TabularConnector`
  reuses that same `ConnectorContext.connection_id` slot to carry a `dataset_id` instead (see
  `tabular.py`'s module docstring on that reuse) — a value `phi_column_classifications` never has a
  row for. `confirmed_policy` was therefore always `{}` for every dataset-backed query, so every
  column — including ones already correctly classified at upload time — fell through to
  `resolve_column_policy`'s blind name-heuristic, which does not know about this pipeline's numeric
  override and pseudonymizes `documentation_minutes` on every single read.
- **Two options considered, both rejected before the fix actually taken.** (1) Extend
  `resolve_column_policy`'s heuristic fallback itself to special-case numeric-looking column names —
  rejected: would apply platform-wide, silently weakening the fail-closed default for every live
  connector (DHIS2/FHIR/REST/SQL) this ADR exists to protect, not just uploaded datasets. (2, as
  originally proposed) Have `TabularConnector` skip `PhiRedactingConnector`'s re-check entirely —
  rejected after scoping: a blanket connector-type skip would also stop protecting a dataset column
  whose classification is corrected to be MORE protective after upload
  (`app/fabric/structured_dataset_correction.py`) but whose already-stored rows haven't been
  re-transformed yet — exactly the case this wrapper's defense-in-depth exists to catch.
- **Fix taken: a third, more precisely-scoped option.** `load_dataset_column_policy()`
  (`app/core/phi_policy.py`) — sources `confirmed_policy` from `structured_dataset_columns` (the
  table `apply_column_transform` actually used to produce `row_data` at upload time) instead of
  `phi_column_classifications`, used by `PhiRedactingConnector.query()` specifically when
  `connector_type == "tabular"`. The re-check itself is untouched — same `resolve_column_policy`
  resolution point, same fail-closed fallback to the heuristic for any column with no stored
  metadata (verified, not just asserted: `tests/test_phi_redacting_connector.py::
  test_dataset_column_with_no_stored_metadata_falls_back_to_heuristic_not_error` synthetically
  constructs a `row_data` key with no matching `StructuredDatasetColumn` row and confirms
  `resolve_column_policy` still returns a real, protective policy rather than erroring or passing
  the value through raw) — only the confirmed-policy *source* changes, and only for this one
  connector type. Tenant-verified the same way `load_connection_policy` is: a `dataset_id` that
  doesn't exist, or belongs to a different tenant, resolves to `{}` rather than leaking that
  tenant's classifications (`test_dataset_belonging_to_another_tenant_is_not_used`). Defense-in-depth
  for a genuinely-still-identifying dataset column is unaffected —
  `test_dataset_confirmed_direct_identifier_is_still_pseudonymized` confirms a `direct_identifier`
  column is still pseudonymized on read.
- **Live-verified**, not just unit-tested: a real chat turn against the small Cardiology/Oncology
  test dataset, forced to bypass tenant memory recall (see the "stale memory" finding below) and
  re-invoke `data.query_uploads` live, returned `documentation_minutes` as real numbers (`40`, `44`,
  `42`) in both the structured artifact and the narrated answer — no `phi_tok_` token anywhere.
- **Two adjacent findings surfaced while tracing this, neither fixed here, both disclosed rather
  than silently patched or silently dropped:**
  - **`TabularConnector.query()` performs no tenant-ownership check on the dataset it loads**
    (`session.get(StructuredDataset, dataset_id)` — any authenticated tenant that can guess or
    otherwise obtain another tenant's `dataset_id` can query that tenant's uploaded data through
    `data.query_uploads`). Pre-existing, found during this investigation, unrelated to the PHI-policy
    fix above — `load_dataset_column_policy` added its own tenant check specifically to avoid making
    this worse, but the connector's own query path is unguarded. Not fixed here: a real,
    access-control-shaped gap, not a PHI-classification one, deserving its own fix and its own
    review rather than a fold-in.
  - **`PhiRedactingConnector._apply_policy`'s `PSEUDONYMIZE` branch double-pseudonymizes a dataset
    column that is itself a `provider_identifier`/`direct_identifier`** (e.g. `provider_name`): such
    a column is stored as a `phi_tok_...` token in `row_data` *at upload time* already, and the
    read-time re-check — now correctly resolving the SAME `pseudonymize` strategy from
    `structured_dataset_columns` — pseudonymizes that already-tokenized string a second time,
    producing a second, different token that does not match the one stored in
    `phi_column_classifications`-keyed lookups elsewhere. This is **not new** — it existed identically
    before today's fix (the old blind heuristic assigns the same `PROVIDER_IDENTIFIER`/`PSEUDONYMIZE`
    strategy via the same name-hint list for a column named `provider_name`), so today's change
    neither introduces nor worsens it, and does not fix it either. A real, separate correctness gap
    for any identifying dataset column re-read through `data.query_uploads`, tracked here as its own
    deferred item.
- **A third, non-code finding from the live-verification step itself:** re-running the exact chat
  request that originally exposed this bug, in a brand-new conversation, returned the *old*, wrong,
  pre-fix `phi_tok_...` answer — not because the fix didn't work, but because the planner's
  cross-conversation tenant memory (`app/memory/recall.py`) had already recorded that wrong answer
  from an earlier turn and recited it from memory instead of re-invoking `data.query_uploads` at
  all (`_capability_selection.py`'s own reasoning: "already known from prior conversation memory; no
  capability or workflow is needed"). Forcing a fresh capability call (an explicit "ignore past
  memory, re-query live" instruction) confirmed the underlying fix is correct. Left as-is: this is
  expected memory-recall behavior working as designed, not a defect in this fix, but it does mean a
  wrong answer recorded before a data or policy correction can persist and be recited as fact until
  a fresh turn overwrites it — worth being aware of for any future correction, not just this one.
