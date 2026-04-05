"""
Database connection testers for PostgreSQL, MySQL, and MongoDB.

Each driver:
  • Opens a bare (non-pooled) connection
  • Runs a minimal verification query
  • Returns a structured TestResult dict
  • Closes the connection regardless of outcome
  • Never logs credentials — sanitises error messages before returning

Timeout: 10 seconds per driver.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict

logger = logging.getLogger("hiva.platform.db_connector")

# Error code constants
_EC_TIMEOUT = "TIMEOUT"
_EC_AUTH = "AUTH_FAILED"
_EC_DB_NOT_FOUND = "DB_NOT_FOUND"
_EC_SSL = "SSL_ERROR"
_EC_CONN_REFUSED = "CONN_REFUSED"
_EC_INSUFFICIENT_PRIV = "INSUFFICIENT_PRIVILEGE"
_EC_UNSUPPORTED = "UNSUPPORTED_DB_TYPE"
_EC_UNKNOWN = "UNKNOWN_ERROR"

_TIMEOUT = 10  # seconds


def _sanitise_error(msg: str, *secrets: str) -> str:
    """Remove any credential values that may appear in driver error messages."""
    for secret in secrets:
        if secret and secret in msg:
            msg = msg.replace(secret, "***")
    return msg


def _classify_pg_error(exc: Exception) -> str:
    name = type(exc).__name__
    msg = str(exc).lower()
    if "password authentication failed" in msg or "authentication" in msg:
        return _EC_AUTH
    if "database" in msg and "does not exist" in msg:
        return _EC_DB_NOT_FOUND
    if "ssl" in msg or "certificate" in msg:
        return _EC_SSL
    if "connection refused" in msg or "could not connect" in msg:
        return _EC_CONN_REFUSED
    if "permission denied" in msg or "privilege" in msg:
        return _EC_INSUFFICIENT_PRIV
    if "InvalidAuthorizationSpecification" in name:
        return _EC_AUTH
    return _EC_UNKNOWN


def _classify_mysql_error(exc: Exception) -> str:
    msg = str(exc).lower()
    # aiomysql errors have errno attribute
    errno = getattr(exc, "args", [None])[0] if hasattr(exc, "args") else None
    if errno in (1045, 1044):
        return _EC_AUTH
    if errno == 1049:
        return _EC_DB_NOT_FOUND
    if "ssl" in msg or "certificate" in msg:
        return _EC_SSL
    if "refused" in msg or "can't connect" in msg:
        return _EC_CONN_REFUSED
    if errno in (1142, 1143):
        return _EC_INSUFFICIENT_PRIV
    return _EC_UNKNOWN


def _classify_mongo_error(exc: Exception) -> str:
    msg = str(exc).lower()
    if "authentication" in msg or "auth" in msg or "credentials" in msg:
        return _EC_AUTH
    if "ssl" in msg or "tls" in msg or "certificate" in msg:
        return _EC_SSL
    if "refused" in msg or "failed to connect" in msg:
        return _EC_CONN_REFUSED
    if "not authorized" in msg:
        return _EC_INSUFFICIENT_PRIV
    return _EC_UNKNOWN


# ── PostgreSQL ────────────────────────────────────────────────────────────────

async def test_postgresql(
    host: str,
    port: int,
    database_name: str,
    username: str,
    password: str,
    ssl_mode: str = "require",
) -> Dict[str, Any]:
    import ssl as _ssl
    try:
        import asyncpg
    except ImportError:
        return {
            "success": False,
            "latency_ms": 0,
            "db_version": None,
            "error": "asyncpg driver not installed",
            "error_code": _EC_UNSUPPORTED,
        }

    ssl_ctx: Any = False
    if ssl_mode == "require":
        ssl_ctx = _ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = _ssl.CERT_NONE
    elif ssl_mode == "verify-full":
        ssl_ctx = _ssl.create_default_context()
        ssl_ctx.check_hostname = True
        ssl_ctx.verify_mode = _ssl.CERT_REQUIRED

    t0 = time.monotonic()
    conn = None
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(
                host=host,
                port=port,
                user=username,
                password=password,
                database=database_name,
                ssl=ssl_ctx if ssl_ctx is not False else None,
                timeout=_TIMEOUT,
            ),
            timeout=_TIMEOUT + 2,
        )
        version = await conn.fetchval("SELECT version()")
        # Verify SELECT privilege
        await conn.fetchval(
            "SELECT COUNT(*)::int FROM information_schema.tables "
            "WHERE table_schema NOT IN ('pg_catalog','information_schema')"
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "success": True,
            "latency_ms": latency_ms,
            "db_version": str(version) if version else "PostgreSQL",
            "error": None,
            "error_code": None,
        }
    except asyncio.TimeoutError:
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "db_version": None,
            "error": f"Connection timed out after {_TIMEOUT}s",
            "error_code": _EC_TIMEOUT,
        }
    except Exception as exc:
        error_code = _classify_pg_error(exc)
        safe_msg = _sanitise_error(str(exc), password, username)
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "db_version": None,
            "error": safe_msg,
            "error_code": error_code,
        }
    finally:
        if conn:
            try:
                await conn.close()
            except Exception:
                pass


# ── MySQL ─────────────────────────────────────────────────────────────────────

async def test_mysql(
    host: str,
    port: int,
    database_name: str,
    username: str,
    password: str,
    ssl_mode: str = "require",
) -> Dict[str, Any]:
    try:
        import aiomysql
    except ImportError:
        return {
            "success": False,
            "latency_ms": 0,
            "db_version": None,
            "error": "aiomysql driver not installed",
            "error_code": _EC_UNSUPPORTED,
        }

    ssl_params: Any = None
    if ssl_mode in ("require", "verify-full"):
        import ssl as _ssl
        ssl_ctx = _ssl.create_default_context()
        if ssl_mode == "require":
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = _ssl.CERT_NONE
        ssl_params = ssl_ctx

    t0 = time.monotonic()
    conn = None
    try:
        conn = await asyncio.wait_for(
            aiomysql.connect(
                host=host,
                port=port,
                user=username,
                password=password,
                db=database_name,
                connect_timeout=_TIMEOUT,
                ssl=ssl_params,
            ),
            timeout=_TIMEOUT + 2,
        )
        async with conn.cursor() as cur:
            await cur.execute("SELECT VERSION()")
            row = await cur.fetchone()
            version = f"MySQL {row[0]}" if row else "MySQL"
            # Verify SELECT privilege
            await cur.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = DATABASE()"
            )
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "success": True,
            "latency_ms": latency_ms,
            "db_version": version,
            "error": None,
            "error_code": None,
        }
    except asyncio.TimeoutError:
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "db_version": None,
            "error": f"Connection timed out after {_TIMEOUT}s",
            "error_code": _EC_TIMEOUT,
        }
    except Exception as exc:
        error_code = _classify_mysql_error(exc)
        safe_msg = _sanitise_error(str(exc), password, username)
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "db_version": None,
            "error": safe_msg,
            "error_code": error_code,
        }
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


# ── MongoDB ───────────────────────────────────────────────────────────────────

async def test_mongodb(
    host: str,
    port: int,
    database_name: str,
    username: str,
    password: str,
    ssl_mode: str = "require",
) -> Dict[str, Any]:
    try:
        import motor.motor_asyncio as motor_async
    except ImportError:
        return {
            "success": False,
            "latency_ms": 0,
            "db_version": None,
            "error": "motor driver not installed",
            "error_code": _EC_UNSUPPORTED,
        }

    from urllib.parse import quote_plus

    tls_params = ""
    if ssl_mode == "require":
        tls_params = "&tls=true&tlsAllowInvalidCertificates=true"
    elif ssl_mode == "verify-full":
        tls_params = "&tls=true"

    safe_user = quote_plus(username)
    safe_pass = quote_plus(password)
    uri = f"mongodb://{safe_user}:{safe_pass}@{host}:{port}/{database_name}{tls_params}"

    t0 = time.monotonic()
    client = None
    try:
        client = motor_async.AsyncIOMotorClient(
            uri,
            serverSelectionTimeoutMS=_TIMEOUT * 1000,
            connectTimeoutMS=_TIMEOUT * 1000,
            socketTimeoutMS=_TIMEOUT * 1000,
        )
        # Ping confirms connectivity and authentication
        result = await asyncio.wait_for(
            client.admin.command("ping"),
            timeout=_TIMEOUT + 2,
        )

        # Verify the target database is accessible
        db_names = await asyncio.wait_for(
            client.list_database_names(),
            timeout=_TIMEOUT,
        )

        # Get server version
        try:
            build_info = await client.admin.command("buildInfo")
            version = f"MongoDB {build_info.get('version', 'unknown')}"
        except Exception:
            version = "MongoDB"

        if database_name not in db_names:
            return {
                "success": False,
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "db_version": version,
                "error": f"Database '{database_name}' not found or not accessible",
                "error_code": _EC_DB_NOT_FOUND,
            }

        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "success": True,
            "latency_ms": latency_ms,
            "db_version": version,
            "error": None,
            "error_code": None,
        }
    except asyncio.TimeoutError:
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "db_version": None,
            "error": f"Connection timed out after {_TIMEOUT}s",
            "error_code": _EC_TIMEOUT,
        }
    except Exception as exc:
        error_code = _classify_mongo_error(exc)
        safe_msg = _sanitise_error(str(exc), password, username)
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "db_version": None,
            "error": safe_msg,
            "error_code": error_code,
        }
    finally:
        if client:
            try:
                client.close()
            except Exception:
                pass


# ── Dispatcher ────────────────────────────────────────────────────────────────

async def test_connection(
    *,
    db_type: str,
    host: str,
    port: int,
    database_name: str,
    username: str,
    password: str,
    ssl_mode: str = "require",
) -> Dict[str, Any]:
    """Dispatch to the correct driver based on db_type."""
    if db_type == "postgresql":
        return await test_postgresql(host, port, database_name, username, password, ssl_mode)
    elif db_type == "mysql":
        return await test_mysql(host, port, database_name, username, password, ssl_mode)
    elif db_type == "mongodb":
        return await test_mongodb(host, port, database_name, username, password, ssl_mode)
    else:
        return {
            "success": False,
            "latency_ms": 0,
            "db_version": None,
            "error": f"Unsupported db_type: {db_type!r}",
            "error_code": _EC_UNSUPPORTED,
        }
