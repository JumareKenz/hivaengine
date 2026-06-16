"""
Accuracy test fixtures — imports shared integration fixtures.
"""
import pytest

# Re-use integration fixtures for DB setup
pytest_plugins = ["tests.integration.conftest"]


def pytest_collection_modifyitems(config, items):
    """Skip all accuracy tests in automated runs (requires live LLM + platform DB)."""
    for item in items:
        if "tests/accuracy" in str(item.fspath):
            item.add_marker(
                pytest.mark.skip(
                    reason="live_llm accuracy tests skipped in automated run — execute manually with `pytest tests/accuracy/ -m live_llm` when platform DB is available"
                )
            )
