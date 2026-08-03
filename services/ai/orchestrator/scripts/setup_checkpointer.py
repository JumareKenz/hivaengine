"""
One-time (per-environment) setup for LangGraph's Postgres checkpointer tables.

Run this ONCE, after alembic has run the app schema migrations, and BEFORE running
alembic/versions/*_grant_checkpoint_tables_to_app_role.py. It connects as the owner
role (settings.CHECKPOINTER_SETUP_DSN) because AsyncPostgresSaver.setup() issues
CREATE TABLE, and hiva_orchestrator_app is deliberately never granted CREATE — see
app/main.py's lifespan for why the runtime connection stays on the lesser-privileged role.

Usage:
    cd services/ai/orchestrator && python -m scripts.setup_checkpointer
"""

import asyncio

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.core.config import settings


async def main() -> None:
    async with AsyncPostgresSaver.from_conn_string(settings.CHECKPOINTER_SETUP_DSN) as saver:
        await saver.setup()
    print("Checkpoint tables created (checkpoints, checkpoint_blobs, checkpoint_writes, checkpoint_migrations).")


if __name__ == "__main__":
    asyncio.run(main())
