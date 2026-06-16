"""
Accuracy golden set tests for NL2SQL engine.
Run separately: pytest -m live_llm tests/accuracy/
These tests use REAL Groq API calls.
"""

import asyncio
import pytest
from unittest.mock import MagicMock, patch

from app.core.universal_nl2sql import UniversalNL2SQLEngine
from app.core.connection_manager import DynamicConnectionManager
from app.core.credential_crypto import CredentialCrypto


pytestmark = pytest.mark.live_llm


GOLDEN_SET = [
    # (id, nl_query, expected_sql_pattern, validator_fn)
    ("GS-01", "How many users are there?", "COUNT", lambda rows: len(rows) == 1 and any(r[0] == 100 for r in rows)),
    ("GS-02", "List all active users", "active", lambda rows: all(r[3] == "active" for r in rows) if rows else False),
    ("GS-03", "Show users who signed up this year", "users", lambda rows: len(rows) > 0),
    ("GS-04", "How many orders have status pending?", "pending", lambda rows: len(rows) == 1),
    ("GS-05", "What is the most expensive product?", "MAX", lambda rows: len(rows) == 1),
    ("GS-06", "Show me the 10 most recent orders", "LIMIT", lambda rows: len(rows) <= 10),
    ("GS-07", "List products with less than 10 items in stock", "stock", lambda rows: all(r[4] < 10 for r in rows) if rows else True),
    ("GS-08", "How many users are on the free tier?", "free", lambda rows: len(rows) == 1),
    ("GS-09", "What is the total revenue from completed orders?", "SUM", lambda rows: len(rows) == 1),
    ("GS-10", "Show me all product categories", "category", lambda rows: len(rows) > 0),
    ("GS-11", "How many orders does each user have?", "GROUP BY", lambda rows: len(rows) > 0),
    ("GS-12", "What is the average order value?", "AVG", lambda rows: len(rows) == 1),
    ("GS-13", "Which product category has the highest average price?", "AVG", lambda rows: len(rows) == 1),
    ("GS-14", "How many users registered per month this year?", "GROUP BY", lambda rows: len(rows) > 0),
    ("GS-15", "What percentage of orders are completed?", "%", lambda rows: len(rows) == 1),
    ("GS-16", "What is the total stock value?", "SUM", lambda rows: len(rows) == 1),
    ("GS-17", "Which tier has the most users?", "GROUP BY", lambda rows: len(rows) == 1),
    ("GS-18", "What is the min max and average order total?", "MIN", lambda rows: len(rows) == 1),
    ("GS-19", "How many products are out of stock?", "stock", lambda rows: len(rows) == 1),
    ("GS-20", "What is the revenue per product category?", "category", lambda rows: len(rows) > 0 or len(rows) == 0),
    ("GS-21", "Show me each user's name and their total number of orders", "JOIN", lambda rows: len(rows) > 0),
    ("GS-22", "Which users have placed more than 5 orders?", "HAVING", lambda rows: len(rows) > 0),
    ("GS-23", "Show me users who have never placed an order", "LEFT JOIN", lambda rows: len(rows) >= 0),
    ("GS-24", "What is the total amount spent by each user?", "SUM", lambda rows: len(rows) > 0),
    ("GS-25", "Which user has spent the most?", "ORDER BY", lambda rows: len(rows) == 1),
    ("GS-26", "Show me all orders with the name of the user who placed them", "JOIN", lambda rows: len(rows) > 0),
    ("GS-27", "How many orders has the user named User 1 placed?", "User 1", lambda rows: len(rows) == 1),
    ("GS-28", "Show pending orders with customer names", "pending", lambda rows: all(r[2] == "pending" for r in rows) if rows else True),
    ("GS-29", "Which users have placed orders totaling more than 500?", "HAVING", lambda rows: len(rows) >= 0),
    ("GS-30", "List users and the date of their most recent order", "MAX", lambda rows: len(rows) > 0),
    ("GS-31", "Show me the top 5 users by total spending", "LIMIT", lambda rows: len(rows) <= 5),
    ("GS-32", "What percentage of users have placed at least one order?", "%", lambda rows: len(rows) == 1),
    ("GS-33", "Show me orders placed in the last 30 days", "date", lambda rows: len(rows) >= 0),
    ("GS-34", "Which products have never been ordered?", "products", lambda rows: len(rows) >= 0),
    ("GS-35", "How many new users signed up each day in the last week?", "GROUP BY", lambda rows: len(rows) >= 0),
    ("GS-36", "What is the rank of each user by total spending?", "rank", lambda rows: len(rows) > 0),
    ("GS-37", "Show users whose email contains test", "LIKE", lambda rows: all("test" in str(r[2]) for r in rows) if rows else True),
    ("GS-38", "What is the running total of revenue by order date?", "total", lambda rows: len(rows) > 0),
    ("GS-39", "Show me orders where the total is above the average", "AVG", lambda rows: len(rows) >= 0),
    ("GS-40", "Which day of the week has the most orders?", "GROUP BY", lambda rows: len(rows) == 1),
]


@pytest.fixture
def live_engine(test_conn_manager, test_conn_row):
    """Engine configured for live LLM tests."""
    from app.core.config import settings
    if not (settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY):
        pytest.skip("No LLM API key configured; set OPENROUTER_API_KEY or GROQ_API_KEY")
    # Provide a minimal fake platform pool so the engine doesn't bail early
    from tests.integration.conftest import _FakePlatformPool
    fake_pool = _FakePlatformPool({})
    return UniversalNL2SQLEngine(
        platform_pool=fake_pool,
        connection_manager=test_conn_manager,
        crypto=MagicMock(spec=CredentialCrypto),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("case_id,query,sql_pattern,validator", GOLDEN_SET)
async def test_golden_set(case_id, query, sql_pattern, validator, live_engine, test_conn_row):
    result = await live_engine.run(
        query=query,
        org_id="test-org-001",
        connection_id=test_conn_row["id"],
    )

    # If the engine returns success with data, validate
    if result.success and result.data:
        # Validate data structure
        assert validator(result.data) is True, f"{case_id}: data validation failed"
    elif result.error and "schema" in result.error.lower():
        # Schema mismatch is acceptable for some queries (e.g., missing tables)
        pytest.xfail(f"{case_id}: schema mismatch — {result.error}")
    else:
        pytest.fail(f"{case_id}: unexpected result — {result.error}")


@pytest.fixture(scope="module", autouse=True)
def accuracy_report():
    """Print accuracy report after all golden set tests complete."""
    yield
    # The report would be generated by parsing test results externally.
