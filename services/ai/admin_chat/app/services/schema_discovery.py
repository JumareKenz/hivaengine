"""
Schema discovery for arbitrary org databases.

Crawls INFORMATION_SCHEMA (MySQL) or pg_catalog (Postgres) to build a
JSON snapshot of tables + columns.  Results are cached in org_schema_cache
with a configurable TTL.

The snapshot JSON structure:
{
  "db_type": "mysql",
  "database": "osun_his",
  "total_tables": 47,
  "captured_at": "2026-03-02T09:00:00Z",
  "tables": [
    {
      "name": "claims",
      "estimated_rows": 14320,
      "columns": [
        {"name": "id",    "type": "int",     "nullable": false, "key": "PRI"},
        {"name": "lga",   "type": "varchar", "nullable": true,  "key": ""},
        ...
      ]
    },
    ...
  ]
}

Limits
──────
• MAX_TABLES: 200 – beyond this, tables are sorted by estimated_rows DESC
  and only the top 200 are included so the LLM prompt stays manageable.
• Discovery uses read-only INFORMATION_SCHEMA queries (safe even on
  read-only connections).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from .universal_sql_sanitizer import sanitize_or_raise

logger = logging.getLogger("hiva.schema_discovery")

MAX_TABLES = 200


async def discover_schema(
    conn_row: Dict[str, Any],
    org_id: str,
    manager,  # DynamicConnectionManager (avoid circular import)
) -> Dict[str, Any]:
    """
    Connect to the org DB, crawl schema metadata, return the snapshot dict.
    Does NOT persist to cache – see ``refresh_schema_cache``.
    """
    conn_id = conn_row["id"]
    db_type = conn_row["db_type"]

    async with manager.get_connection(conn_id, conn_row, org_id) as (conn, _):
        if db_type == "mysql":
            return await _discover_mysql(conn, conn_row)
        elif db_type == "postgresql":
            return await _discover_postgres(conn, conn_row)
        else:
            raise ValueError(f"Schema discovery not implemented for db_type={db_type!r}")


async def _discover_mysql(conn, conn_row: Dict[str, Any]) -> Dict[str, Any]:
    """Crawl MySQL INFORMATION_SCHEMA."""
    async with conn.cursor() as cur:
        # Current database name
        await cur.execute("SELECT DATABASE()")
        row = await cur.fetchone()
        db_name = row[0] if row else conn_row.get("database_name_encrypted", "unknown")

        # Columns with table statistics
        await cur.execute("""
            SELECT
                c.TABLE_NAME,
                c.COLUMN_NAME,
                c.DATA_TYPE,
                c.IS_NULLABLE,
                c.COLUMN_KEY,
                COALESCE(t.TABLE_ROWS, 0) AS est_rows
            FROM information_schema.COLUMNS c
            JOIN information_schema.TABLES t
              ON t.TABLE_SCHEMA = c.TABLE_SCHEMA
             AND t.TABLE_NAME  = c.TABLE_NAME
            WHERE c.TABLE_SCHEMA = DATABASE()
              AND t.TABLE_TYPE = 'BASE TABLE'
            ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION
        """)
        rows = await cur.fetchall()

    return _build_snapshot(rows, db_type="mysql", db_name=db_name)


async def _discover_postgres(conn, conn_row: Dict[str, Any]) -> Dict[str, Any]:
    """Crawl PostgreSQL information_schema + pg_stat_user_tables."""
    rows = await conn.fetch("""
        SELECT
            c.table_name,
            c.column_name,
            c.udt_name           AS data_type,
            c.is_nullable,
            CASE
                WHEN kcu.column_name IS NOT NULL THEN 'PRI'
                ELSE ''
            END                  AS column_key,
            COALESCE(s.n_live_tup, 0) AS est_rows
        FROM information_schema.columns c
        LEFT JOIN information_schema.key_column_usage kcu
            ON  kcu.table_schema    = c.table_schema
            AND kcu.table_name      = c.table_name
            AND kcu.column_name     = c.column_name
            AND EXISTS (
                SELECT 1 FROM information_schema.table_constraints tc
                WHERE tc.constraint_name = kcu.constraint_name
                  AND tc.constraint_type = 'PRIMARY KEY'
            )
        LEFT JOIN pg_stat_user_tables s
            ON  s.schemaname = c.table_schema
            AND s.relname    = c.table_name
        WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
          AND c.table_schema = 'public'
        ORDER BY c.table_name, c.ordinal_position
    """)

    # asyncpg returns Record objects; convert to plain tuples
    tuples = [
        (r["table_name"], r["column_name"], r["data_type"],
         r["is_nullable"], r["column_key"], r["est_rows"])
        for r in rows
    ]

    # Fetch current database name
    db_name = await conn.fetchval("SELECT current_database()")
    return _build_snapshot(tuples, db_type="postgresql", db_name=db_name or "")


def _build_snapshot(
    rows: List[Any],
    db_type: str,
    db_name: str,
) -> Dict[str, Any]:
    """
    Convert flat column rows into the nested snapshot dict.
    Each row: (table_name, column_name, data_type, is_nullable, column_key, est_rows)
    """
    tables: Dict[str, Dict[str, Any]] = {}

    for table_name, col_name, data_type, is_nullable, column_key, est_rows in rows:
        if table_name not in tables:
            tables[table_name] = {
                "name": table_name,
                "estimated_rows": int(est_rows or 0),
                "columns": [],
            }
        tables[table_name]["columns"].append({
            "name": col_name,
            "type": str(data_type).lower(),
            "nullable": str(is_nullable).upper() in ("YES", "TRUE", "1"),
            "key": str(column_key or ""),
        })

    # Sort by estimated_rows DESC, cap at MAX_TABLES
    sorted_tables = sorted(
        tables.values(),
        key=lambda t: t["estimated_rows"],
        reverse=True,
    )[:MAX_TABLES]

    return {
        "db_type": db_type,
        "database": db_name,
        "total_tables": len(tables),
        "included_tables": len(sorted_tables),
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "tables": sorted_tables,
    }


# ── Cache read / write ────────────────────────────────────────────────────────

async def get_cached_schema(
    conn_id: str,
    platform_pool,  # asyncpg.Pool
) -> Optional[Dict[str, Any]]:
    """Return cached schema if present and not expired, else None."""
    async with platform_pool.acquire() as db:
        row = await db.fetchrow(
            "SELECT schema_json, expires_at FROM org_schema_cache "
            "WHERE conn_id = $1 ORDER BY captured_at DESC LIMIT 1",
            conn_id,
        )
    if not row:
        return None
    expires_at = row["expires_at"]
    if expires_at and expires_at < datetime.now(timezone.utc):
        return None  # expired
    return dict(row["schema_json"])


async def save_schema_cache(
    conn_id: str,
    schema_json: Dict[str, Any],
    ttl_seconds: int,
    platform_pool,  # asyncpg.Pool
) -> None:
    """Upsert schema snapshot into org_schema_cache."""
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=ttl_seconds)
    cache_id = str(uuid.uuid4())

    async with platform_pool.acquire() as db:
        # Delete stale entries for this connection first
        await db.execute(
            "DELETE FROM org_schema_cache WHERE conn_id = $1",
            conn_id,
        )
        await db.execute(
            """
            INSERT INTO org_schema_cache (id, conn_id, schema_json, captured_at, expires_at)
            VALUES ($1, $2, $3, $4, $5)
            """,
            cache_id,
            conn_id,
            json.dumps(schema_json),
            now,
            expires_at,
        )

    logger.info("Schema cached for conn_id=%s (expires %s)", conn_id, expires_at)


async def refresh_schema_cache(
    conn_row: Dict[str, Any],
    org_id: str,
    manager,
    platform_pool,
    ttl_seconds: int,
) -> Dict[str, Any]:
    """Discover + persist schema.  Returns the fresh snapshot."""
    schema = await discover_schema(conn_row, org_id, manager)
    await save_schema_cache(conn_row["id"], schema, ttl_seconds, platform_pool)
    return schema
