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
from urllib.parse import quote_plus as _quote_plus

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

    if db_type == "mongodb":
        creds = conn_row.get("_plaintext")
        if creds:
            # Fast path: plaintext creds already available (set by sync worker).
            return await _discover_mongodb(conn_row, creds)
        # Fallback: build/reuse the Motor pool via the manager so that the
        # connection manager handles credential decryption internally.
        async with manager.get_connection(conn_id, conn_row, org_id) as (db, _):
            return await _discover_mongodb_from_db(db, conn_row)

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


async def _discover_mongodb(
    conn_row: Dict[str, Any],
    creds: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Sample up to 100 documents per collection to infer schema.

    MongoDB has no enforced schema — field names and types are inferred
    from the sample.  Fields with inconsistent types across documents are
    marked as 'mixed'.  Nested objects and arrays are noted but not recursed
    into (keeps the prompt compact).
    """
    try:
        from motor.motor_asyncio import AsyncIOMotorClient
    except ImportError:
        raise RuntimeError("motor is required for MongoDB schema discovery. pip install motor")

    host = creds["host"]
    port = creds.get("port", 27017)
    db_name = creds["database_name"]
    username = creds.get("username", "")
    password = creds.get("password", "")

    if username:
        uri = (
            f"mongodb://{_quote_plus(username)}:{_quote_plus(password)}"
            f"@{host}:{port}/{_quote_plus(db_name)}"
        )
    else:
        uri = f"mongodb://{host}:{port}/{_quote_plus(db_name)}"

    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=10_000)
    try:
        db = client[db_name]
        collection_names = await db.list_collection_names()
        tables: List[Dict[str, Any]] = []

        for coll_name in collection_names[:MAX_TABLES]:
            try:
                sample_docs = await db[coll_name].find({}).limit(100).to_list(length=100)
            except Exception:
                sample_docs = []

            doc_count = await db[coll_name].estimated_document_count()

            # Infer fields from sample
            field_types: Dict[str, set] = {}
            for doc in sample_docs:
                for key, val in doc.items():
                    if key == "_id":
                        continue
                    t = _mongo_type(val)
                    field_types.setdefault(key, set()).add(t)

            # Discover indexes to help the LLM choose efficient $match fields
            indexed_fields: set = set()
            try:
                async for idx in db[coll_name].list_indexes():
                    for key in idx.get("key", {}):
                        if key != "_id":
                            indexed_fields.add(key)
            except Exception:
                pass

            columns = []
            for field_name, type_set in field_types.items():
                col_type = list(type_set)[0] if len(type_set) == 1 else "mixed"
                columns.append({
                    "name": field_name,
                    "type": col_type,
                    "nullable": True,
                    "key": "IDX" if field_name in indexed_fields else "",
                })

            tables.append({
                "name": coll_name,
                "estimated_rows": int(doc_count),
                "columns": columns,
            })

        # Sort by estimated doc count DESC
        tables.sort(key=lambda t: t["estimated_rows"], reverse=True)

        return {
            "db_type": "mongodb",
            "database": db_name,
            "total_tables": len(collection_names),
            "included_tables": len(tables),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "tables": tables,
            "_note": "Column types inferred from 100-document sample; not schema-enforced.",
        }
    finally:
        client.close()


def _mongo_type(value) -> str:
    """Map a Python value to a compact MongoDB type label."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if value is None:
        return "null"
    return type(value).__name__


async def _discover_mongodb_from_db(
    db: Any,
    conn_row: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Discover MongoDB schema from an existing AsyncIOMotorDatabase object.

    Called when plaintext credentials are not available in conn_row and the
    Motor client was obtained via the DynamicConnectionManager pool instead.
    Behaviour is identical to _discover_mongodb.
    """
    db_name: str = db.name
    collection_names = await db.list_collection_names()
    tables: List[Dict[str, Any]] = []

    for coll_name in collection_names[:MAX_TABLES]:
        try:
            sample_docs = await db[coll_name].find({}).limit(100).to_list(length=100)
        except Exception:
            sample_docs = []

        doc_count = await db[coll_name].estimated_document_count()

        field_types: Dict[str, set] = {}
        for doc in sample_docs:
            for key, val in doc.items():
                if key == "_id":
                    continue
                t = _mongo_type(val)
                field_types.setdefault(key, set()).add(t)

        # Discover indexes to help the LLM choose efficient $match fields
        indexed_fields: set = set()
        try:
            async for idx in db[coll_name].list_indexes():
                for key in idx.get("key", {}):
                    if key != "_id":
                        indexed_fields.add(key)
        except Exception:
            pass

        columns = []
        for field_name, type_set in field_types.items():
            col_type = list(type_set)[0] if len(type_set) == 1 else "mixed"
            columns.append({
                "name": field_name,
                "type": col_type,
                "nullable": True,
                "key": "IDX" if field_name in indexed_fields else "",
            })

        tables.append({
            "name": coll_name,
            "estimated_rows": int(doc_count),
            "columns": columns,
        })

    tables.sort(key=lambda t: t["estimated_rows"], reverse=True)

    return {
        "db_type": "mongodb",
        "database": db_name,
        "total_tables": len(collection_names),
        "included_tables": len(tables),
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "tables": tables,
        "_note": "Column types inferred from 100-document sample; not schema-enforced.",
    }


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
    # asyncpg returns JSONB columns as a Python str (JSON text), not a dict.
    # json.loads() deserialises it back to the original snapshot dict.
    raw = row["schema_json"]
    return json.loads(raw) if isinstance(raw, str) else dict(raw)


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
        # asyncpg's JSONB codec expects a JSON string (str), not a Python dict.
        # Pass json.dumps(schema_json) so asyncpg stores it as a proper JSONB object.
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

    logger.info(
        "Schema cached for conn_id=%s tables=%d (expires %s)",
        conn_id, len(schema_json.get("tables", [])), expires_at,
    )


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
