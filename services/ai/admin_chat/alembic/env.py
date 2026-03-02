"""
Alembic migration environment.

Reads PLATFORM_DB_URL from the environment so the same migration can be
run against dev, staging, and production databases without editing config.

Usage
─────
  # Apply all pending migrations
  PLATFORM_DB_URL=postgresql://user:pass@localhost/hiva_platform alembic upgrade head

  # Generate a new migration after model changes
  PLATFORM_DB_URL=... alembic revision --autogenerate -m "add org tier column"

  # Roll back one step
  PLATFORM_DB_URL=... alembic downgrade -1
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# Alembic Config object – gives access to .ini file values
config = context.config

# Interpret alembic.ini [loggers] section
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Override SQLAlchemy URL from environment
platform_db_url = os.environ.get("PLATFORM_DB_URL")
if not platform_db_url:
    raise RuntimeError(
        "PLATFORM_DB_URL environment variable is required to run migrations.\n"
        "Example: PLATFORM_DB_URL=postgresql://user:pass@localhost/hiva_platform alembic upgrade head"
    )
config.set_main_option("sqlalchemy.url", platform_db_url)

# No MetaData object (we use raw SQL in migrations, not declarative models)
target_metadata = None


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (generate SQL script, no DB connection)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against a live DB connection."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
