"""VettingDataLoader.list_recent_claims — the new agency-scoped discovery query
(SQL_LIST_RECENT_CLAIMS, data_loader.py)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.vetting.data_loader import VettingDataLoader


def _mock_aiomysql_connection(rows: list[tuple], columns: list[str]):
    cursor = MagicMock()
    cursor.execute = AsyncMock()
    cursor.fetchall = AsyncMock(return_value=rows)
    cursor.description = [(c,) for c in columns]

    cursor_cm = MagicMock()
    cursor_cm.__aenter__ = AsyncMock(return_value=cursor)
    cursor_cm.__aexit__ = AsyncMock(return_value=False)

    connection = MagicMock(spec=["cursor"])  # aiomysql shape only — no `.fetch`/`.fetchrow`
    connection.cursor = MagicMock(return_value=cursor_cm)
    return connection, cursor


@pytest.mark.asyncio
async def test_list_recent_claims_scopes_and_parameterizes_the_query():
    connection, cursor = _mock_aiomysql_connection(
        rows=[("CLM0657298413", "2026-07-31T09:40:00", None, 45000.0)],
        columns=["claim_id", "created_at", "status", "total_amount"],
    )
    loader = VettingDataLoader()

    result = await loader.list_recent_claims(connection, agency_id=90, since="2026-07-01", limit=20)

    assert result == [
        {"claim_id": "CLM0657298413", "created_at": "2026-07-31T09:40:00", "status": None, "total_amount": 45000.0}
    ]
    sql, params = cursor.execute.call_args.args
    assert params == {"agency_id": 90, "since": "2026-07-01", "limit": 20}
    assert "agency_id = %(agency_id)s" in sql
    assert "created_at >= %(since)s" in sql
    assert "LIMIT %(limit)s" in sql


@pytest.mark.asyncio
async def test_list_recent_claims_returns_empty_list_for_no_matches():
    connection, _ = _mock_aiomysql_connection(rows=[], columns=["claim_id"])
    loader = VettingDataLoader()

    result = await loader.list_recent_claims(connection, agency_id=90, since="2026-07-01", limit=20)

    assert result == []
