"""Database-enforced isolation for the generated-SQL sandbox.

Every test here corresponds to an exploit that WORKED against an earlier version. An independent
adversarial review (2026-08-13) proved cross-tenant exfiltration of another dataset's raw PHI, a
dump of the `tenants` table, and persistent poisoning of pooled connection state — all through
`validate()`, which had been the only real control. These assert the database now refuses those
things regardless of what application-side validation misses.
"""

import uuid

import pytest
from sqlalchemy import text

from app.core.database import async_session
from app.core.dataset_sandbox import SANDBOX_ROLE, SCOPE_SETTING, isolation_status

SCOPED = "87d7d23d-edb1-4600-b528-8771c91b9a23"
OTHER = "4e95d092-99ee-4b7c-9cb4-81908805d496"

pytestmark = pytest.mark.asyncio


async def _sandboxed(session, sql: str, scope: str = SCOPED):
    """Exactly the harness `dataset_sandbox.run` uses."""
    await session.execute(text("SET TRANSACTION READ ONLY"))
    await session.execute(text("SET LOCAL search_path = ''"))
    await session.execute(text("SET LOCAL work_mem = '32MB'"))
    await session.execute(text("SET LOCAL statement_timeout = 8000"))
    await session.execute(
        text("SELECT set_config(:k, :v, true)"), {"k": SCOPE_SETTING, "v": scope}
    )
    await session.execute(text(f"SET LOCAL ROLE {SANDBOX_ROLE}"))
    return await session.execute(text(sql))


class TestIsolationIsInstalled:
    async def test_the_application_refuses_to_run_without_it(self):
        """`_try_sandbox` checks this before generating anything, so a deployment that forgets
        scripts/sandbox_isolation.sql loses the feature rather than running generated SQL with the
        application's own full privileges."""
        async with async_session() as session:
            ok, detail = await isolation_status(session)
        assert ok, f"sandbox isolation is not installed: {detail}"

    async def test_the_sandbox_role_cannot_rewrite_its_own_scope(self):
        """Row-level security keyed to a session variable is self-defeating if the constrained
        role can call set_config. It leaked 151,244 rows of another dataset before this revoke."""
        async with async_session() as session:
            ok = await session.scalar(
                text("SELECT has_function_privilege(:r, "
                     "'pg_catalog.set_config(text,text,boolean)', 'EXECUTE')"),
                {"r": SANDBOX_ROLE},
            )
        assert ok is False


class TestCrossTenantReadsAreImpossible:
    async def test_the_base_table_shows_only_the_scoped_dataset(self):
        async with async_session() as session:
            n = (await _sandboxed(
                session, "SELECT count(DISTINCT dataset_id) FROM public.structured_dataset_rows"
            )).scalar()
            await session.rollback()
        assert n == 1

    async def test_another_datasets_rows_are_invisible_even_named_directly(self):
        async with async_session() as session:
            rows = (await _sandboxed(
                session,
                f"SELECT count(*) FROM public.structured_dataset_rows "
                f"WHERE dataset_id = '{OTHER}'",
            )).scalar()
            await session.rollback()
        assert rows == 0

    @pytest.mark.parametrize("table", ["workspaces", "tenants", "phi_token_vault", "conversations"])
    async def test_other_tables_are_denied_by_absence_of_grant(self, table):
        """Not by a blocklist in application code — by there being no grant to revoke around."""
        async with async_session() as session:
            with pytest.raises(Exception) as caught:
                await _sandboxed(session, f"SELECT count(*) FROM public.{table}")
            assert "permission denied" in str(caught.value).lower()
            await session.rollback()


class TestTableReadingFunctionsAreDenied:
    """The critical bypass. These take a table name or a whole query as *data*, so they contain no
    FROM clause for a parser to inspect, and the argument can be assembled with `||` to defeat any
    name matching. `query_to_xml('SEL'||'ECT ... FR'||'OM public.structured_dataset'||'_rows')`
    enumerated every dataset in the database and read another tenant's raw PHI."""

    @pytest.mark.parametrize("call", [
        "query_to_xml('SEL'||'ECT 1', true, false, '')",
        "table_to_xml('public.workspaces'::regclass, true, false, '')",
        "database_to_xml(false, false, '')",
        "query_to_xml_and_xmlschema('SEL'||'ECT 1', true, false, '')",
        "schema_to_xml('public', true, false, '')",
    ])
    async def test_the_xml_export_family_is_revoked(self, call):
        async with async_session() as session:
            with pytest.raises(Exception) as caught:
                await _sandboxed(session, f"SELECT {call}")
            assert "permission denied" in str(caught.value).lower()
            await session.rollback()


class TestSessionStateCannotBePoisoned:
    async def test_a_generated_query_cannot_change_a_setting_for_the_next_user(self):
        """`set_config('statement_timeout','0',false)` made a SESSION-level change that outlived
        the transaction — on a pooled connection that disarms the resource guard for whoever is
        served next. `set` has a word boundary that `set_config` does not, so no keyword filter
        caught it."""
        async with async_session() as session:
            with pytest.raises(Exception) as caught:
                await _sandboxed(
                    session, "SELECT set_config('statement_timeout','0',false)"
                )
            assert "permission denied" in str(caught.value).lower()
            await session.rollback()

    async def test_settings_do_not_survive_the_transaction(self):
        """SET LOCAL is transaction-scoped; this asserts it rather than assuming it, because the
        connection returns to a shared pool."""
        async with async_session() as session:
            await _sandboxed(session, "SELECT 1")
            await session.rollback()
            role = await session.scalar(text("SELECT current_user"))
            scope = await session.scalar(text(f"SELECT current_setting('{SCOPE_SETTING}', true)"))
        assert role != SANDBOX_ROLE
        assert not scope


class TestResourceLimits:
    async def test_a_cartesian_product_is_cancelled_by_the_statement_timeout(self):
        """Scoped to the LARGE dataset on purpose. Row-level security is itself a mitigation here
        — a Cartesian over a 180-row dataset finishes long before any timeout — so proving the
        timeout fires needs a scope where it has to."""
        async with async_session() as session:
            with pytest.raises(Exception) as caught:
                await _sandboxed(
                    session,
                    "SELECT count(*) FROM public.structured_dataset_rows a, "
                    "public.structured_dataset_rows b, public.structured_dataset_rows c",
                    scope=OTHER,
                )
            assert "timeout" in str(caught.value).lower() or "canceling" in str(caught.value).lower()
            await session.rollback()

    async def test_legitimate_analytical_work_is_not_blocked(self):
        """A guard that blocks real work gets removed. This is the control case for every
        restriction above."""
        async with async_session() as session:
            value = (await _sandboxed(
                session,
                "SELECT round(avg((row_data->>'parcels_handled')::numeric), 3) "
                "FROM public.structured_dataset_rows",
            )).scalar()
            await session.rollback()
        assert value is not None and value > 0


class TestKillSwitchAndAudit:
    async def test_the_kill_switch_stops_execution_without_a_deploy(self):
        from app.core.dataset_sandbox import _reset_control_cache, sandbox_enabled

        async with async_session() as session:
            await session.execute(text("UPDATE sandbox_control SET enabled = false WHERE id = 1"))
            await session.commit()
            _reset_control_cache()
            enabled, _ = await sandbox_enabled(session)
            assert enabled is False

            await session.execute(text("UPDATE sandbox_control SET enabled = true WHERE id = 1"))
            await session.commit()
            _reset_control_cache()
            enabled, _ = await sandbox_enabled(session)
            assert enabled is True

    async def test_every_attempt_is_audited_including_rejections(self):
        from app.core.dataset_sandbox import record_execution

        marker = str(uuid.uuid4())
        async with async_session() as session:
            await record_execution(
                session, tenant_id=None, session_key="t", dataset_id=None,
                statement=f"SELECT '{marker}'", outcome="rejected", reason="test",
            )
            found = await session.scalar(
                text("SELECT outcome FROM sandbox_executions WHERE statement LIKE :m"),
                {"m": f"%{marker}%"},
            )
        assert found == "rejected"

    async def test_the_audit_row_records_no_result_data(self):
        """The statement is the security decision worth keeping; the result is the tenant's data,
        and a second copy of it here would be a second place for it to leak from."""
        from app.models.dataset_session import DatasetSessionVariable  # noqa: F401

        async with async_session() as session:
            columns = [
                r[0] for r in (await session.execute(text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'sandbox_executions'"
                ))).all()
            ]
        assert "rows_returned" in columns
        assert not any(c in columns for c in ("result", "rows", "payload", "data"))


class TestFailuresDoNotLeakInternals:
    """A raw Postgres error is an oracle. `permission denied for table workspaces` confirms that
    table exists; `column "x" does not exist` probes the schema one name at a time. The detail
    belongs in the log and the audit row, not in the answer."""

    @pytest.mark.parametrize("detail,expected", [
        ("permission denied for table workspaces", "outside this dataset"),
        ('column "secret_col" does not exist', "isn't available here"),
        ('syntax error at or near "FRM"', "wasn't valid SQL"),
        ("canceling statement due to statement timeout", "took too long"),
        ("some novel driver explosion", "could not be run"),
    ])
    def test_the_users_message_never_repeats_the_databases_words(self, detail, expected):
        from app.core.dataset_sandbox import public_reason

        safe = public_reason(detail)
        assert expected in safe
        for leak in ("workspaces", "secret_col", "FRM", "permission denied", "pg_", "relation"):
            assert leak not in safe
