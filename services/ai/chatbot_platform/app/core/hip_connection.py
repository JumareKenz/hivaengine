"""
HIP Database Connection Manager

Provides a single shared connection to the HIP MySQL database for vetting service.
Read-only access to claims data.
"""

import logging
from typing import Optional

import aiomysql
from app.core.config import settings

logger = logging.getLogger(__name__)

# Singleton connection pool
_hip_pool: Optional[aiomysql.Pool] = None


async def get_hip_pool() -> aiomysql.Pool:
    """Get or create the HIP database connection pool."""
    global _hip_pool

    if _hip_pool is None:
        # Get credentials from settings (loads from .env)
        hip_host = getattr(settings, 'HIP_DB_HOST', 'claimify-api.hayokmedicare.ng')
        hip_port = getattr(settings, 'HIP_DB_PORT', 3306)
        hip_db = getattr(settings, 'HIP_DB_NAME', 'hip')
        hip_user = getattr(settings, 'HIP_DB_USER', 'hipnanle')
        hip_password = getattr(settings, 'HIP_DB_PASSWORD', '')

        logger.info(f"Creating HIP database connection pool to {hip_host}:{hip_port}")

        _hip_pool = await aiomysql.create_pool(
            host=hip_host,
            port=hip_port,
            db=hip_db,
            user=hip_user,
            password=hip_password,
            minsize=1,
            maxsize=5,
            autocommit=True,
            echo=False,
            pool_recycle=3600,  # Recycle connections every hour to prevent stale connections
        )

        logger.info(
            f"HIP pool created: {_hip_pool.size}/{_hip_pool.maxsize} connections"
        )

    return _hip_pool


async def get_hip_connection():
    """
    Get a connection from the HIP pool with health check.

    Returns a connection object that has both cursor() and execute() methods
    for compatibility with the data loader.

    Usage in data_loader:
        conn = await get_hip_connection()
        async with conn.cursor() as cursor:
            await cursor.execute("SELECT ...")
    """
    pool = await get_hip_pool()
    # Return a connection context that can be used directly
    conn = await pool.acquire()

    # Health check: verify connection is alive
    try:
        await conn.ping()
    except Exception as e:
        logger.warning(f"Connection ping failed, releasing connection: {e}")
        pool.release(conn)
        # Try again with a fresh connection
        conn = await pool.acquire()
        await conn.ping()

    # Add a flag so data_loader knows this is aiomysql
    conn._connection_type = "aiomysql"
    return conn


async def close_hip_pool():
    """Close the HIP connection pool (called on shutdown)."""
    global _hip_pool

    if _hip_pool is not None:
        logger.info("Closing HIP connection pool")
        _hip_pool.close()
        await _hip_pool.wait_closed()
        _hip_pool = None
