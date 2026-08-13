"""
Dedicated engine/session for `phi_tenant_keys` and `phi_token_vault`. Since the HIVA Connect
migration, these two tables live on a separate, BAA-covered Postgres instance — not this
service's own `hiva_orchestrator` database (app/core/database.py). The ORM models
(app/models/phi_token_vault.py) are still declared on that module's shared `Base` for Alembic
autogenerate purposes, but no migration against this engine is ever run from this service; DDL
against HIVA Connect is applied out of band. `phi_column_classifications` is NOT part of this
move (still lives in hiva_orchestrator, still uses app/core/database.py) — it has a live foreign
key to `connections`, which stays local.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

_engine = (
    create_async_engine(
        settings.PHI_VAULT_DATABASE_URL,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT,
        pool_pre_ping=True,
        echo=settings.DEBUG,
    )
    if settings.PHI_VAULT_DATABASE_URL
    else None
)
_sessionmaker = (
    async_sessionmaker(_engine, class_=AsyncSession, expire_on_commit=False) if _engine is not None else None
)


@asynccontextmanager
async def phi_vault_session() -> AsyncIterator[AsyncSession]:
    """Drop-in replacement for `app.core.database.async_session()` at the three PHI-vault call
    sites (phi_transform_apply.py, phi_redacting.py, phi_reidentify.py). Raises rather than
    silently falling back to the local database when unconfigured — matching phi_taxonomy.py's
    own fail-closed posture for PHI handling."""
    if _sessionmaker is None:
        raise RuntimeError(
            "PHI_VAULT_DATABASE_URL is not configured — refusing to fall back to the local "
            "hiva_orchestrator database for phi_tenant_keys/phi_token_vault access."
        )
    async with _sessionmaker() as session:
        try:
            yield session
        finally:
            await session.close()
