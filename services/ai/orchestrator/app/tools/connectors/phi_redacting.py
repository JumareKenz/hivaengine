"""
PHI de-identification choke point. See ADR-011 (docs/platform/adr/ADR-011-phi-deidentification-
choke-point.md) for why this wraps `Connector` here, in `app/tools/connectors/`, rather than
living in `app/fabric/` or wrapping `ConnectorCapability`: the conversational graph
(`QueryDataTool.call()`, `app/tools/registry.py`) and the capability API
(`ConnectorCapability.execute()`, `app/fabric/connector_capability.py`) are two independent code
paths that both obtain their connector instance from `ConnectorRegistry` — wrapping there is the
only place neither path can bypass. Living under `app/tools/connectors/` (a sibling of every real
connector, not under `app/fabric/`) also respects this package's own documented one-way dependency
rule (`app/fabric/__init__.py`: "Nothing [in app/fabric] is imported by app/graph/** or
app/tools/**") — `app/tools/registry.py` needs to import this wrapper, and tools must never import
fabric.

Two distinct leak surfaces are handled here, per ADR-011:

- `result.data` (structured rows) — column-level transform, keyed by the tenant's confirmed policy
  (`app/core/phi_policy.py`): `phi_column_classifications` for a live-connector `connection_id`, or
  `structured_dataset_columns` for `TabularConnector`'s dataset-backed `connection_id` (see
  `load_dataset_column_policy` — a live connection and an uploaded dataset store their confirmed
  classification in different tables, so which loader runs is keyed off `connector_type`). Falls
  back to a name-heuristic for any column neither source has an entry for.
- `result.answer`/`result.explanation` (an LLM-narrated string, already composed upstream before
  this connector ever sees it) — every raw direct-identifier value found in `data` is
  literal-substring-replaced with the same token used in the transformed data, then a regex
  backstop (`redact_free_text`) catches anything shaped like a known PII pattern that wasn't a
  `data` column at all.

That second bullet only cleans the text a caller ultimately sees/stores — it cannot un-send a
request an outbound connector already made. `fhir.py`/`rest_api.py` compose their own `answer` via
an internal LLM call (endpoint-plan-then-summarize) *inside* their own `query()`, before this
wrapper ever runs — by the time `query()` here scrubs the narrative, the raw row values it's
scrubbing FROM already reached the external model provider once, as that connector's own prompt.
`transform_rows_for_llm_narration` below exists for exactly that: a connector building its own
narration prompt calls it first, so the prompt itself is already transformed — same policy
resolution and transform this class applies to `result.data` moments later, just run earlier, by
the caller, on its own copy of the rows. Not needed by `TabularConnector` (upload-time
`apply_column_transform` already protects the only data it narrates from) or `PubmedConnector`
(public literature, not tenant PHI).
"""

from __future__ import annotations

import logging
import uuid

from app.core.database import async_session
from app.core.phi_key_manager import get_or_create_tenant_keys
from app.core.phi_policy import ColumnPolicy, load_connection_policy, load_dataset_column_policy, resolve_column_policy
from app.core.phi_taxonomy import TransformStrategy
from app.core.phi_token_service import pseudonymize, pseudonymize_batch
from app.core.phi_transforms import generalize_age, generalize_dob, generalize_geography, redact_free_text
from app.core.phi_vault_database import phi_vault_session
from app.tools.connectors.base import Connector, ConnectorContext, ConnectorQueryResult, SchemaDescriptor

logger = logging.getLogger("hiva.tools.phi_redacting")


async def _resolve_connection_id(
    tenant_id: uuid.UUID, ctx: ConnectorContext, connector_type: str
) -> uuid.UUID | None:
    if ctx.connection_id:
        try:
            return uuid.UUID(ctx.connection_id)
        except ValueError:
            return None

    from app.repositories.connection_repo import ConnectionRepository

    async with async_session() as session:
        connection = await ConnectionRepository(session).get_default(tenant_id, connector_type)
    return connection.connection_id if connection else None


async def _apply_policy(session, tenant_id, connection_id, column_name, value, policy: ColumnPolicy):
    strategy = policy.transform_strategy
    if strategy is TransformStrategy.PASSTHROUGH:
        return value
    if strategy is TransformStrategy.PSEUDONYMIZE:
        column_key = f"{connection_id}:{column_name}"
        return await pseudonymize(session, tenant_id, column_key, str(value))
    if strategy is TransformStrategy.GENERALIZE_DATE:
        return generalize_dob(value)
    if strategy is TransformStrategy.GENERALIZE_AGE:
        return generalize_age(value)
    if strategy is TransformStrategy.GENERALIZE_GEOGRAPHY:
        return generalize_geography(value if isinstance(value, str) else str(value))
    if strategy is TransformStrategy.REDACT:
        return redact_free_text(value if isinstance(value, str) else str(value))
    return value  # pragma: no cover — exhaustive over TransformStrategy's members


async def transform_rows_for_llm_narration(
    ctx: ConnectorContext, connector_type: str, rows: list[dict]
) -> list[dict]:
    """For a connector's OWN internal LLM call that narrates an `answer` from rows it just fetched
    — must be called BEFORE that prompt is built (see this module's docstring for why the
    `PhiRedactingConnector` class alone, applied after `query()` returns, is too late for that
    surface specifically). Resolves the exact same confirmed-policy-or-heuristic each column will
    get from `PhiRedactingConnector.query()`'s own use of `_apply_policy` a moment later, so a
    value transformed here is transformed identically (and, for PSEUDONYMIZE, to the SAME token —
    `pseudonymize()`'s dedup lookup makes re-deriving it from the same raw value idempotent) to
    what ends up in `result.data`.
    Fails closed: a `ctx.tenant_id` that isn't a valid UUID means no policy can be resolved at all,
    so every column is masked rather than sent through unexamined.
    """
    if not rows:
        return rows

    try:
        tenant_id = uuid.UUID(ctx.tenant_id)
    except ValueError:
        logger.warning(
            "transform_rows_for_llm_narration: non-UUID tenant_id %r, redacting every column.", ctx.tenant_id
        )
        return [{k: "[REDACTED]" for k in row} for row in rows]

    connection_id = await _resolve_connection_id(tenant_id, ctx, connector_type)
    if connection_id is None:
        confirmed_policy: dict[str, ColumnPolicy] = {}
    else:
        async with async_session() as session:
            confirmed_policy = await load_connection_policy(session, tenant_id, connection_id)

    transformed_rows = []
    async with phi_vault_session() as session:
        for row in rows:
            new_row = dict(row)
            for column_name, value in row.items():
                if value is None:
                    continue
                policy = resolve_column_policy(column_name, confirmed_policy)
                new_row[column_name] = await _apply_policy(session, tenant_id, connection_id, column_name, value, policy)
            transformed_rows.append(new_row)
    return transformed_rows


class PhiRedactingConnector:
    """Wraps a real `Connector`, transforming its `query()` output per the tenant's confirmed PHI
    column classification before any caller — capability API, workflow, or conversational graph —
    sees it. Constructing this around a connector and registering the result in its place (see
    `app/tools/registry.py::build_default_connector_registry`) is the entire integration; nothing
    downstream needs to know the wrapping exists.
    """

    def __init__(self, inner: Connector) -> None:
        self._inner = inner

    @property
    def connector_type(self) -> str:
        """Not a ClassVar here (unlike a real connector) because one wrapper class serves every
        wrapped connector type — the type is only known once an instance is constructed around a
        specific inner connector. `ConnectorRegistry.register()` reads this off the instance
        (`connector.connector_type`), so a property is transparent to every existing caller."""
        return self._inner.connector_type

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        return await self._inner.fetch_schema(ctx)

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        result = await self._inner.query(natural_language_query, ctx)
        if not result.success or not result.data:
            # Nothing to transform — either the query failed (nothing to leak) or returned no
            # rows. `answer`/`explanation` could theoretically still narrate PHI with zero `data`
            # rows (e.g. a narrated error message quoting a name), but that is not a shape any
            # connector in this codebase currently produces on a no-data result, and inventing
            # protection for a case that cannot occur today is not worth the complexity.
            return result

        try:
            tenant_id = uuid.UUID(ctx.tenant_id)
        except ValueError:
            logger.warning("PhiRedactingConnector: non-UUID tenant_id %r, cannot apply policy.", ctx.tenant_id)
            return result

        connection_id = await _resolve_connection_id(tenant_id, ctx, self.connector_type)
        if connection_id is None:
            # No connection to key a stored policy against. Rather than pass data through
            # unprotected, fall back to the pure name-heuristic for every column — the same
            # fail-closed posture `resolve_column_policy` already applies to any individual
            # unclassified column, just with an empty confirmed-policy map.
            confirmed_policy: dict[str, ColumnPolicy] = {}
        elif self.connector_type == "tabular":
            # `connection_id` here is actually a `dataset_id` (see tabular.py's module docstring
            # on that slot reuse) — `structured_dataset_columns`, not `phi_column_classifications`,
            # is where an uploaded dataset's per-column classification actually lives.
            async with async_session() as session:
                confirmed_policy = await load_dataset_column_policy(session, tenant_id, connection_id)
        else:
            async with async_session() as session:
                confirmed_policy = await load_connection_policy(session, tenant_id, connection_id)

        # Resolve each COLUMN's policy once, not once per cell — every row a structured connector
        # returns shares the same column set, so resolve_column_policy's (cheap, local) result is
        # identical for every row a given column appears in.
        column_names: set[str] = set()
        for row in result.data:
            column_names.update(row.keys())
        column_policies = {name: resolve_column_policy(name, confirmed_policy) for name in column_names}

        # PSEUDONYMIZE columns are resolved a whole column at a time, across every row in THIS
        # result — not per cell. A connector like TabularConnector can return every row of a
        # dataset (not just what an LLM narration bounds itself to, see tabular.py), so a per-cell
        # pseudonymize() call here scales with row count against a real, remote (~94ms/call)
        # database — the exact defect that made a chat query against a real ~150k-row dataset take
        # hours instead of seconds (first found live, not in a test; see pseudonymize_batch()'s own
        # docstring for the identical fix already applied to upload ingestion).
        pseudonymize_columns = [
            name for name, policy in column_policies.items()
            if policy.transform_strategy is TransformStrategy.PSEUDONYMIZE
        ]
        token_maps: dict[str, dict[str, str]] = {}
        if pseudonymize_columns:
            async with phi_vault_session() as vault_session:
                cached_keys = await get_or_create_tenant_keys(vault_session, tenant_id)
                try:
                    for column_name in pseudonymize_columns:
                        values = [
                            str(row[column_name]) for row in result.data if row.get(column_name) is not None
                        ]
                        token_maps[column_name] = await pseudonymize_batch(
                            vault_session, tenant_id, f"{connection_id}:{column_name}", values, keys=cached_keys,
                        )
                finally:
                    cached_keys.zero()

        substitutions: dict[str, str] = {}  # raw value -> token/generalized value, for narrative scrubbing
        transformed_rows = []
        for row in result.data:
            new_row = dict(row)
            for column_name, value in row.items():
                if value is None:
                    continue
                policy = column_policies[column_name]
                if policy.transform_strategy is TransformStrategy.PSEUDONYMIZE:
                    new_value = token_maps[column_name].get(str(value), value)
                else:
                    # Never PSEUDONYMIZE here — that strategy is fully resolved above. Every
                    # remaining strategy (PASSTHROUGH/GENERALIZE_*/REDACT) is a pure local
                    # function, so `session` is passed but never actually touched.
                    new_value = await _apply_policy(None, tenant_id, connection_id, column_name, value, policy)
                if new_value != value:
                    new_row[column_name] = new_value
                    substitutions[str(value)] = str(new_value)
            transformed_rows.append(new_row)

        result.data = transformed_rows
        result.answer = self._scrub_narrative(result.answer, substitutions)
        result.explanation = self._scrub_narrative(result.explanation, substitutions)
        return result

    def _scrub_narrative(self, text: str | None, substitutions: dict[str, str]) -> str | None:
        if not text:
            return text
        scrubbed = text
        for raw, replacement in substitutions.items():
            if raw and raw in scrubbed:
                scrubbed = scrubbed.replace(raw, replacement)
        return redact_free_text(scrubbed)

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        return await self._inner.test_connection(ctx)
