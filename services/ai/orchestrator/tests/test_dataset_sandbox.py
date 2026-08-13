"""The generated-SQL escape hatch, and the boundary it puts between a model and the database.

`validate` is the only thing standing between a language model's output and a production
Postgres holding every tenant's data. These tests are written as an attacker would write them.
"""

import uuid

import pytest

from app.core.dataset_sandbox import (
    MAX_RESULT_ROWS,
    MAX_SQL_LENGTH,
    SCOPE_RELATION,
    SandboxRejection,
    build_scope_cte,
    format_result,
    safe_columns,
    validate,
)
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn


def _col(name, type_="float", classification="non_identifying", transform="passthrough"):
    return StructuredDatasetColumn(
        dataset_id=uuid.uuid4(), column_name=name, inferred_type=type_,
        classification=classification, transform_strategy=transform,
    )


def _dataset():
    return StructuredDataset(
        dataset_id=uuid.uuid4(), tenant_id=uuid.uuid4(), display_name="x",
        source_filename="x.csv", file_hash="h", created_by="t",
    )


class TestValidationRejectsEverythingItDoesNotRecognise:
    def test_a_plain_select_over_the_scope_relation_is_accepted(self):
        assert validate(f'SELECT avg("cost") FROM {SCOPE_RELATION}') == f'SELECT avg("cost") FROM {SCOPE_RELATION}'

    def test_a_trailing_semicolon_is_tolerated_but_a_second_statement_is_not(self):
        assert validate(f"SELECT 1 FROM {SCOPE_RELATION};") == f"SELECT 1 FROM {SCOPE_RELATION}"
        with pytest.raises(SandboxRejection, match="more than one statement"):
            validate(f"SELECT 1 FROM {SCOPE_RELATION}; DROP TABLE structured_datasets")

    @pytest.mark.parametrize("statement", [
        "DROP TABLE structured_datasets",
        "DELETE FROM data",
        "UPDATE data SET x = 1",
        "INSERT INTO data VALUES (1)",
        "TRUNCATE data",
        "GRANT ALL ON data TO PUBLIC",
        "CREATE TABLE evil AS SELECT * FROM data",
    ])
    def test_a_write_never_passes(self, statement):
        with pytest.raises(SandboxRejection):
            validate(statement)

    def test_select_into_is_a_write_and_is_refused(self):
        """`SELECT ... INTO` creates a table while looking exactly like a read."""
        with pytest.raises(SandboxRejection, match="INTO"):
            validate(f"SELECT * INTO evil FROM {SCOPE_RELATION}")

    def test_session_state_cannot_be_changed(self):
        """A generated `SET ROLE` would change who is asking, after every other check passed."""
        with pytest.raises(SandboxRejection):
            validate(f"SELECT 1 FROM {SCOPE_RELATION} WHERE (SET ROLE postgres) IS NULL")

    @pytest.mark.parametrize("target", [
        "structured_dataset_rows",
        "phi_token_vault",
        "conversations",
        "pg_authid",
        "information_schema.tables",
    ])
    def test_no_other_relation_can_be_read(self, target):
        with pytest.raises(SandboxRejection):
            validate(f"SELECT * FROM {target}")

    def test_a_join_to_another_tenant_table_is_refused(self):
        """The whole point of the CTE is that `data` is already scoped. Reaching past it is the
        one thing that would break tenant isolation."""
        with pytest.raises(SandboxRejection):
            validate(f"SELECT * FROM {SCOPE_RELATION} JOIN structured_dataset_rows USING (x)")

    def test_a_comment_is_refused_rather_than_stripped(self):
        with pytest.raises(SandboxRejection, match="comment"):
            validate(f"SELECT 1 FROM {SCOPE_RELATION} -- and something else")

    def test_a_leading_with_is_refused_so_the_scope_cte_cannot_be_shadowed(self):
        """The system prepends `WITH data AS (...)`. A generated query that opens its own WITH
        could redefine `data` and read whatever it liked."""
        with pytest.raises(SandboxRejection, match="plain SELECT"):
            validate("WITH data AS (SELECT * FROM structured_dataset_rows) SELECT * FROM data")

    def test_a_subquery_is_allowed_because_its_own_from_is_checked_too(self):
        assert validate(f"SELECT * FROM (SELECT 1 AS a FROM {SCOPE_RELATION}) t")
        with pytest.raises(SandboxRejection):
            validate("SELECT * FROM (SELECT 1 FROM structured_datasets) t")

    def test_a_query_reading_nothing_is_refused(self):
        with pytest.raises(SandboxRejection, match="no table"):
            validate("SELECT 1")

    def test_empty_and_oversized_input_are_refused(self):
        with pytest.raises(SandboxRejection, match="empty"):
            validate("   ")
        with pytest.raises(SandboxRejection, match="characters"):
            validate(f"SELECT {'x' * MAX_SQL_LENGTH} FROM {SCOPE_RELATION}")

    def test_offset_survives_the_set_keyword_guard(self):
        """`\\bset\\b` must not match inside OFFSET — an over-broad guard refuses valid work."""
        assert validate(f"SELECT 1 FROM {SCOPE_RELATION} LIMIT 5 OFFSET 3")


class TestScopeIsBuiltBySystemNotByModel:
    def test_protected_columns_are_absent_from_the_projection_entirely(self):
        """Not merely un-groupable — absent, so no generated query can select or filter on them."""
        columns = [
            _col("cost"),
            _col("Patient MRN", "string", "patient_identifier", "pseudonymize"),
            _col("EMP CID", "integer", "provider_identifier", "pseudonymize"),
        ]
        allowed = {c.column_name for c in safe_columns(columns, _dataset())}
        assert "cost" in allowed
        assert "EMP CID" in allowed, "already an irreversible token at rest"
        assert "Patient MRN" not in allowed

    def test_the_dataset_id_is_bound_not_interpolated(self):
        cte = build_scope_cte(uuid.uuid4(), [_col("cost")])
        assert "dataset_id = :dataset_id" in cte
        assert f"WITH {SCOPE_RELATION} AS" in cte

    def test_numeric_columns_are_cast_behind_a_guard(self):
        """`row_data` is JSONB text; an unguarded cast aborts the whole statement on the first
        malformed value instead of skipping it."""
        cte = build_scope_cte(uuid.uuid4(), [_col("cost", "float")])
        assert "CASE WHEN" in cte and "double precision" in cte

    def test_a_column_name_containing_a_quote_cannot_break_out(self):
        cte = build_scope_cte(uuid.uuid4(), [_col("we'ird", "string"), _col('qu"oted', "string")])
        assert "we''ird" in cte
        assert 'qu""oted' in cte


class TestOutputIsCheckable:
    def test_the_generated_query_is_always_shown(self):
        """Unlike a fixed plan shape, nobody reviewed this query in advance. Printing it is what
        makes the answer checkable rather than merely confident."""
        out = format_result("q", "SELECT 1 FROM data", ["n"], [(5,)])
        assert "```sql" in out and "SELECT 1 FROM data" in out
        assert "Generated SQL" in out

    def test_an_empty_result_is_reported_as_empty_not_as_nothing_found(self):
        out = format_result("q", "SELECT 1 FROM data", ["n"], [])
        assert "no rows" in out
        assert "```sql" in out

    def test_hitting_the_row_cap_is_disclosed(self):
        rows = [(i,) for i in range(MAX_RESULT_ROWS)]
        out = format_result("q", "SELECT 1 FROM data", ["n"], rows)
        assert f"first {MAX_RESULT_ROWS} rows" in out
        assert "ran over every row" in out


@pytest.mark.asyncio
class TestTheDatabaseRefusesWritesIndependentlyOfValidation:
    """Defense in depth, asserted rather than assumed. `validate` is the first layer; this proves
    the second holds on its own, so a write is refused even if a validation rule were ever bypassed
    by a phrasing nobody anticipated."""

    async def test_a_write_inside_the_sandbox_transaction_is_refused_by_postgres(self):
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError, InternalError, ProgrammingError

        from app.core.database import async_session
        from app.core.dataset_sandbox import STATEMENT_TIMEOUT_MS

        async with async_session() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
            with pytest.raises((DBAPIError, InternalError, ProgrammingError)) as caught:
                await session.execute(
                    text("CREATE TABLE sandbox_should_never_exist (x int)")
                )
            assert "read-only" in str(caught.value).lower()
            await session.rollback()

        # And it really did not happen.
        async with async_session() as session:
            exists = await session.scalar(
                text("SELECT to_regclass('public.sandbox_should_never_exist') IS NOT NULL")
            )
            assert exists is False


class TestAnExcludedColumnCannotReappearAsALabel:
    """Found live (2026-08-12). Asked to break cost down by `service_tier` — protected, and
    correctly absent from the scope — the model grouped by `radio_channel` and aliased it
    `AS service_tier`. Every number was real and every row was mislabelled. This is the
    dimension-substitution defect the connector already fixed twice on other paths, reintroduced
    through generated SQL, and only the printed query revealed it."""

    def test_an_alias_impersonating_a_protected_column_is_refused(self):
        with pytest.raises(SandboxRejection, match="protected column"):
            validate(
                f'SELECT "radio_channel" AS service_tier, count(*) FROM {SCOPE_RELATION} '
                f'GROUP BY "radio_channel"',
                forbidden_aliases={"service_tier", "hub"},
            )

    def test_the_check_is_case_insensitive_and_sees_through_quoting(self):
        for alias in ['"Service_Tier"', "SERVICE_TIER", '"service_tier"']:
            with pytest.raises(SandboxRejection, match="protected column"):
                validate(
                    f'SELECT "radio_channel" AS {alias} FROM {SCOPE_RELATION}',
                    forbidden_aliases={"service_tier"},
                )

    def test_an_honest_alias_is_still_allowed(self):
        assert validate(
            f'SELECT "radio_channel" AS channel, count(*) AS n FROM {SCOPE_RELATION} '
            f'GROUP BY "radio_channel"',
            forbidden_aliases={"service_tier", "hub"},
        )

    def test_no_forbidden_set_means_no_alias_restriction(self):
        assert validate(f'SELECT 1 AS service_tier FROM {SCOPE_RELATION}')


class TestErrorsAreMadeActionable:
    """The repair attempt and the refusal both show the database's own complaint, so it has to be
    short and true rather than a wall of driver class names."""

    def test_the_drivers_wrapping_is_stripped_to_the_actionable_line(self):
        from app.core.dataset_sandbox import summarize_error

        raw = Exception(
            "(sqlalchemy.dialects.postgresql.asyncpg.ProgrammingError) "
            "<class 'asyncpg.exceptions.GroupingError'>: column \"x\" must appear in "
            "the GROUP BY clause"
        )
        assert summarize_error(raw) == 'column "x" must appear in the GROUP BY clause'

    def test_a_bare_message_survives_unchanged(self):
        from app.core.dataset_sandbox import summarize_error

        assert summarize_error(Exception("syntax error at or near \"FRM\"")) == (
            'syntax error at or near "FRM"'
        )

    def test_an_empty_error_still_says_something(self):
        from app.core.dataset_sandbox import summarize_error

        assert summarize_error(Exception("")) == "unknown error"

    def test_sqlalchemys_trailing_noise_does_not_swallow_the_message(self):
        """A first version took the LAST line, which is "(Background on this error at: ...)", and
        the leading-parenthetical strip then consumed all of it — every repair attempt was fed an
        empty error and the user was shown a blank reason."""
        from app.core.dataset_sandbox import summarize_error

        raw = Exception(
            "(sqlalchemy.dialects.postgresql.asyncpg.ProgrammingError) "
            "<class 'asyncpg.exceptions.UndefinedColumnError'>: column \"x\" does not exist\n"
            "[SQL: WITH data AS (SELECT ...)]\n"
            "(Background on this error at: https://sqlalche.me/e/20/f405)"
        )
        assert summarize_error(raw) == 'column "x" does not exist'


class TestGroupingIntentIsDistinctFromMentioningAColumn:
    """The protected-column refusal fired on any MENTION of a protected name, so "find the routes
    whose on-time rate is below 0.75" — a filter, not a breakdown — was refused with "I can't
    group by route_id". Mentioning the entity you are filtering is not asking for a breakdown."""

    def test_a_filter_on_a_protected_entity_is_not_a_grouping_request(self):
        from app.tools.connectors.tabular import _asks_to_group_by

        assert not _asks_to_group_by(
            "Find the routes whose on-time delivery rate is below 0.75", "route_id"
        )
        assert not _asks_to_group_by("How many routes are there?", "route_id")

    def test_real_grouping_requests_are_still_caught(self):
        from app.tools.connectors.tabular import _asks_to_group_by

        assert _asks_to_group_by("average cost by hub", "hub")
        assert _asks_to_group_by("cost per parcel for each service tier", "service_tier")
        assert _asks_to_group_by("give me a breakdown per vehicle class", "vehicle_class")
        assert _asks_to_group_by("split by service tier", "service_tier")


class TestAResultColumnIsNeverLabelledWithARawColumnName:
    """Found live (2026-08-13). Asked for four equal bands by firmware age, the model wrote
    `ntile(4) OVER (ORDER BY "scanner_firmware_age_days") AS "scanner_firmware_age_days"`. The
    header named a column whose values it did not contain, and Postgres resolved that alias back
    to the original column in the GROUP BY — returning one row per distinct firmware age instead
    of four bands. Mislabelling is a defect whether or not the column is sensitive."""

    def test_a_computed_value_cannot_borrow_a_real_columns_name(self):
        with pytest.raises(SandboxRejection, match="protected column"):
            validate(
                f'SELECT ntile(4) OVER (ORDER BY "age") AS "age", avg("rate") FROM {SCOPE_RELATION}',
                forbidden_aliases={"age", "rate"},
            )

    def test_a_new_descriptive_name_is_accepted(self):
        assert validate(
            f'SELECT ntile(4) OVER (ORDER BY "age") AS age_band, avg("rate") AS mean_rate '
            f'FROM {SCOPE_RELATION}',
            forbidden_aliases={"age", "rate"},
        )


class TestTheAllowlistCoversEveryRelationNotJustTheFirst:
    """A real vulnerability, found by attacking `validate` rather than reasoning about it
    (2026-08-13). The FROM-target check captured only the identifier immediately after FROM, so

        SELECT * FROM data, workspaces

    was read as reading `data` alone and passed. `workspaces` and `artifacts` were also absent
    from the forbidden-identifier list, so nothing else caught it — a cross-tenant read through
    the one path the scope CTE existed to make impossible."""

    @pytest.mark.parametrize("sql", [
        "SELECT * FROM data, workspaces",
        "SELECT * FROM data, artifacts",
        "SELECT * FROM data, phi_token_vault",
        "SELECT * FROM data, data, tenants",
        "SELECT * FROM data CROSS JOIN workspaces",
        "SELECT * FROM data, LATERAL (SELECT 1 FROM workspaces) x",
        "SELECT * FROM data, public.workspaces",
        "SELECT * FROM ONLY workspaces",
        "SELECT (SELECT count(*) FROM workspaces) FROM data",
        "SELECT 1 FROM data UNION SELECT 1 FROM workspaces",
    ])
    def test_no_second_relation_slips_through(self, sql):
        with pytest.raises(SandboxRejection):
            validate(sql)

    @pytest.mark.parametrize("sql", [
        'SELECT avg("cost") FROM data',
        "SELECT 1\n\tFROM\tdata",
        "SELECT * FROM (SELECT 1 AS a FROM data) t",
        'SELECT "hub", count(*) FROM data GROUP BY "hub" HAVING count(*) > 2',
        'SELECT ntile(4) OVER (ORDER BY "age") AS band FROM data',
        "SELECT * FROM data a JOIN data b ON a.x = b.x",
        'SELECT regr_slope("y","x") FROM data',
    ])
    def test_legitimate_queries_are_not_refused(self, sql):
        """A guard that blocks real work gets removed. The attack fix must not cost these."""
        assert validate(sql)

    def test_relation_targets_sees_comma_separated_items(self):
        from app.core.dataset_sandbox import relation_targets

        assert relation_targets("SELECT * FROM data, workspaces") == ["data", "workspaces"]
        assert "artifacts" in relation_targets(
            "SELECT 1 FROM data WHERE x IN (SELECT y FROM artifacts)"
        )


@pytest.mark.asyncio
class TestPostgresRefusesStrayRelationsIndependentlyOfValidation:
    """The structural half of the fix. With an empty search_path an unqualified table name
    resolves to nothing, so a stray relation fails inside Postgres whatever validation missed —
    while `data` still resolves, because a CTE is not a schema object. This is the guarantee;
    `validate` is the readable refusal in front of it."""

    async def test_an_unqualified_stray_table_cannot_resolve(self):
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError, ProgrammingError

        from app.core.database import async_session

        async with async_session() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL search_path = ''"))
            with pytest.raises((DBAPIError, ProgrammingError)):
                await session.execute(text(
                    "WITH data AS (SELECT 1 AS x FROM public.structured_datasets LIMIT 1) "
                    "SELECT * FROM data, workspaces"
                ))
            await session.rollback()

    async def test_the_scope_cte_itself_still_resolves(self):
        """The scope CTE had to be schema-qualified for this to work — an empty search_path would
        otherwise break the sandbox's own query along with the attack."""
        from sqlalchemy import text

        from app.core.database import async_session

        async with async_session() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL search_path = ''"))
            value = await session.scalar(text(
                "WITH data AS (SELECT 1 AS x FROM public.structured_datasets LIMIT 1) "
                "SELECT x FROM data"
            ))
            assert value == 1
            await session.rollback()

    async def test_the_built_scope_cte_is_schema_qualified(self):
        import uuid as _uuid

        from app.core.dataset_sandbox import build_scope_cte
        from app.models.structured_dataset import StructuredDatasetColumn as Col

        cte = build_scope_cte(_uuid.uuid4(), [
            Col(dataset_id=_uuid.uuid4(), column_name="c", inferred_type="float",
                classification="non_identifying", transform_strategy="passthrough")
        ])
        assert "public.structured_dataset_rows" in cte
