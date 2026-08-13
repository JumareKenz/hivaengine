"""
C.1 formalization: proves the Phase A/B migrations applied cleanly and that the app's
least-privilege runtime role (`hiva_orchestrator_app`) has exactly the grants each new table's
migration declares — SELECT/INSERT/UPDATE/DELETE, nothing more (no TRUNCATE/REFERENCES/TRIGGER).
Everything up to now verified this ad hoc via manual psql during A.1/A.2/B.1; this is the
dedicated, permanent regression test.

"Migrations applied cleanly" is proven the same way `test_audit_chain.py` et al. already prove it
for older tables: by using the tables through the real app session (`async_session`, which
connects as `hiva_orchestrator_app`) and, here, additionally, by directly inspecting
`information_schema.role_table_grants` for that role.
"""

import pytest
from sqlalchemy import text

from app.core.database import async_session

NEW_TABLES = [
    "phi_column_classifications",
    "phi_tenant_keys",
    "phi_token_vault",
    "capability_approvals",
    "structured_datasets",
    "structured_dataset_columns",
    "structured_dataset_rows",
]

EXPECTED_PRIVILEGES = {"SELECT", "INSERT", "UPDATE", "DELETE"}


async def test_all_new_tables_exist_and_are_reachable_via_the_app_role():
    """If any Phase A/B migration failed to apply, this query itself fails."""
    async with async_session() as session:
        for table in NEW_TABLES:
            result = await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
            assert result.scalar() is not None


async def test_app_role_has_exactly_the_declared_privileges_on_each_new_table():
    async with async_session() as session:
        for table in NEW_TABLES:
            rows = await session.execute(
                text(
                    "SELECT privilege_type FROM information_schema.role_table_grants "
                    "WHERE table_name = :table AND grantee = 'hiva_orchestrator_app'"
                ),
                {"table": table},
            )
            actual = {r[0] for r in rows.fetchall()}
            assert actual == EXPECTED_PRIVILEGES, (
                f"{table}: expected exactly {EXPECTED_PRIVILEGES} for hiva_orchestrator_app, "
                f"got {actual} — grants have drifted from the migration's own GRANT statement"
            )


async def test_app_role_has_no_ddl_or_ownership_style_privileges():
    """Defense-in-depth: even if a future migration accidentally granted something broader
    (e.g. TRUNCATE, REFERENCES, TRIGGER, or table ownership), this catches it explicitly rather
    than only implicitly failing the exact-set check above."""
    disallowed = {"TRUNCATE", "REFERENCES", "TRIGGER"}
    async with async_session() as session:
        for table in NEW_TABLES:
            rows = await session.execute(
                text(
                    "SELECT privilege_type FROM information_schema.role_table_grants "
                    "WHERE table_name = :table AND grantee = 'hiva_orchestrator_app'"
                ),
                {"table": table},
            )
            actual = {r[0] for r in rows.fetchall()}
            assert not (actual & disallowed), f"{table}: unexpected elevated privileges {actual & disallowed}"


async def test_phi_classification_current_row_unique_index_exists():
    """The partial unique index this whole append-only-versioning scheme depends on
    (ix_phi_classification_current) must actually exist in the live schema, not just in the
    migration source — confirms the migration's index creation, specifically, applied."""
    async with async_session() as session:
        result = await session.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_phi_classification_current'")
        )
        row = result.fetchone()
        assert row is not None, "ix_phi_classification_current is missing from the live schema"
        assert "UNIQUE" in row[0]
        assert "superseded_at IS NULL" in row[0]


async def test_phi_token_vault_lookup_unique_index_exists():
    async with async_session() as session:
        result = await session.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_phi_token_vault_lookup'")
        )
        row = result.fetchone()
        assert row is not None, "ix_phi_token_vault_lookup is missing from the live schema"
        assert "UNIQUE" in row[0]
