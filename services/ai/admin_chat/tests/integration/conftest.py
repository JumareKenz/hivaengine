"""
Integration test fixtures.
Uses a real SQLite file DB for fast, deterministic integration tests.
"""

import asyncio
import hashlib
import os
import random
import tempfile
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.connection_manager import DynamicConnectionManager
from app.core.credential_crypto import CredentialCrypto
from app.core.universal_nl2sql import UniversalNL2SQLEngine, init_universal_engine


# ── Deterministic seed for reproducible test data ───────────────────────────────
random.seed(42)


@pytest.fixture(scope="session")
def sqlite_db_path():
    """Create a persistent SQLite file DB for the test session."""
    fd, path = tempfile.mkstemp(suffix=".sqlite", prefix="hiva_test_")
    os.close(fd)

    async def _seed():
        conn = await aiosqlite.connect(path)
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                status TEXT DEFAULT 'active',
                tier TEXT DEFAULT 'free'
            )
        """)
        await conn.execute("""
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                user_id INTEGER REFERENCES users(id),
                total REAL NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        await conn.execute("""
            CREATE TABLE products (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                price REAL NOT NULL,
                category TEXT,
                stock INTEGER DEFAULT 0
            )
        """)
        # Seed 100 users
        for i in range(1, 101):
            status = random.choice(["active", "inactive", "suspended"])
            tier = random.choice(["free", "pro", "enterprise"])
            await conn.execute(
                "INSERT INTO users (id, name, email, status, tier) VALUES (?, ?, ?, ?, ?)",
                (i, f"User {i}", f"user{i}@test.com", status, tier),
            )
        # Seed 500 orders
        for i in range(1, 501):
            user_id = random.randint(1, 100)
            total = round(random.uniform(10.0, 1000.0), 2)
            status = random.choice(["pending", "completed", "cancelled"])
            await conn.execute(
                "INSERT INTO orders (id, user_id, total, status) VALUES (?, ?, ?, ?)",
                (i, user_id, total, status),
            )
        # Seed 50 products
        categories = ["electronics", "clothing", "food", "books", "home"]
        for i in range(1, 51):
            cat = random.choice(categories)
            stock = random.randint(0, 100)
            price = round(random.uniform(5.0, 500.0), 2)
            await conn.execute(
                "INSERT INTO products (id, name, price, category, stock) VALUES (?, ?, ?, ?, ?)",
                (i, f"Product {i}", price, cat, stock),
            )
        await conn.commit()
        await conn.close()

    asyncio.get_event_loop().run_until_complete(_seed())
    yield path
    os.unlink(path)


@pytest.fixture
def mock_crypto():
    """Return a CredentialCrypto that returns plaintext (for tests)."""
    crypto = MagicMock(spec=CredentialCrypto)
    crypto.unwrap_dek = MagicMock(return_value=bytearray(b"dek"))
    crypto.decrypt_connection = MagicMock(
        side_effect=lambda data, dek: {
            "host": "localhost",
            "database_name": data.get("database_name", "test"),
            "username": "test",
            "password": "test",
        }
    )
    return crypto


@pytest.fixture
def test_conn_manager(mock_crypto, sqlite_db_path):
    """DynamicConnectionManager wired to our SQLite test DB."""
    mgr = DynamicConnectionManager(crypto=mock_crypto, max_pools_per_org=5)
    return mgr


@pytest.fixture
def test_conn_row(sqlite_db_path):
    """Connection row dict as it would come from org_db_connections."""
    return {
        "id": "test-conn-001",
        "org_id": "test-org-001",
        "display_name": "Test SQLite DB",
        "db_type": "sqlite",
        "host_encrypted": "localhost",
        "port": 0,
        "database_name_encrypted": sqlite_db_path,
        "username_encrypted": "test",
        "encrypted_password": "test",
        "encryption_key_id": "test-key",
        "ssl_mode": "disable",
        "is_primary": True,
        "status": "active",
    }


class _FakePlatformPool:
    """Minimal asyncpg-pool mock backed by aiosqlite for org metadata."""

    def __init__(self, db_path: str):
        self._db_path = db_path

    @asynccontextmanager
    async def acquire(self):
        conn = await aiosqlite.connect(self._db_path)
        try:
            yield conn
        finally:
            await conn.close()


@pytest.fixture(scope="session")
def platform_db_path():
    fd, path = tempfile.mkstemp(suffix=".sqlite", prefix="hiva_platform_")
    os.close(fd)

    async def _seed():
        conn = await aiosqlite.connect(path)
        # Re-create the platform DB tables using SQLite-compatible DDL
        await conn.execute("""
            CREATE TABLE orgs (
                id TEXT PRIMARY KEY,
                slug TEXT UNIQUE,
                name TEXT NOT NULL DEFAULT '',
                tier TEXT NOT NULL DEFAULT 'standard',
                db_conn_limit INTEGER NOT NULL DEFAULT 3,
                chat_rate_limit_per_hour INTEGER NOT NULL DEFAULT 60,
                insight_rate_limit_per_hour INTEGER NOT NULL DEFAULT 20,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await conn.execute("""
            CREATE TABLE org_db_connections (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                display_name TEXT NOT NULL,
                db_type TEXT NOT NULL,
                host_encrypted TEXT NOT NULL,
                port INTEGER NOT NULL,
                database_name_encrypted TEXT NOT NULL,
                username_encrypted TEXT NOT NULL,
                encrypted_password TEXT NOT NULL,
                encryption_key_id TEXT NOT NULL,
                ssl_mode TEXT NOT NULL DEFAULT 'require',
                is_primary INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'testing',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await conn.execute("""
            CREATE TABLE org_api_keys (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                name TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                key_prefix TEXT NOT NULL,
                org_role TEXT NOT NULL DEFAULT 'org_admin',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await conn.execute("""
            CREATE TABLE query_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query_id TEXT NOT NULL,
                org_id TEXT NOT NULL,
                conn_id TEXT,
                user_id TEXT,
                nl_query TEXT,
                generated_sql TEXT,
                row_count_returned INTEGER,
                execution_ms INTEGER,
                was_blocked INTEGER NOT NULL DEFAULT 0,
                block_reason TEXT,
                client_ip TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                entry_hash TEXT,
                previous_hash TEXT
            )
        """)
        await conn.execute("""
            CREATE TABLE org_schema_cache (
                id TEXT PRIMARY KEY,
                conn_id TEXT NOT NULL,
                schema_json TEXT NOT NULL,
                captured_at TEXT NOT NULL DEFAULT (datetime('now')),
                expires_at TEXT NOT NULL
            )
        """)
        await conn.commit()
        await conn.close()

    asyncio.get_event_loop().run_until_complete(_seed())
    yield path
    os.unlink(path)


@pytest.fixture
def seeded_platform_pool(platform_db_path, sqlite_db_path, test_conn_row):
    """Seed the platform DB with one org, one connection, one API key."""
    pool = _FakePlatformPool(platform_db_path)

    async def _seed():
        async with pool.acquire() as conn:
            # Insert org
            await conn.execute(
                "INSERT INTO orgs (id, slug, name, tier) VALUES (?, ?, ?, ?)",
                ("test-org-001", "test-org", "Test Org", "pro"),
            )
            # Insert connection
            await conn.execute(
                """
                INSERT INTO org_db_connections (
                    id, org_id, display_name, db_type, host_encrypted, port,
                    database_name_encrypted, username_encrypted, encrypted_password,
                    encryption_key_id, ssl_mode, is_primary, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    test_conn_row["id"], test_conn_row["org_id"],
                    test_conn_row["display_name"], test_conn_row["db_type"],
                    test_conn_row["host_encrypted"], test_conn_row["port"],
                    test_conn_row["database_name_encrypted"],
                    test_conn_row["username_encrypted"],
                    test_conn_row["encrypted_password"],
                    test_conn_row["encryption_key_id"],
                    test_conn_row["ssl_mode"],
                    1, "active",
                ),
            )
            # Insert API key
            raw_key = "nl2sql_test-org-001_" + "a" * 32
            key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
            await conn.execute(
                "INSERT INTO org_api_keys (id, org_id, name, key_hash, key_prefix, org_role) VALUES (?, ?, ?, ?, ?, ?)",
                ("key-001", "test-org-001", "default", key_hash, raw_key[:16], "org_admin"),
            )
            await conn.commit()

    asyncio.get_event_loop().run_until_complete(_seed())
    return pool


@pytest.fixture
def org_context():
    return {
        "org_id": "test-org-001",
        "tier": "pro",
        "api_key": "nl2sql_test-org-001_" + "a" * 32,
        "connection_id": "test-conn-001",
    }


@pytest.fixture
def mock_groq():
    """Configurable AsyncMock for groq_client.generate."""
    from app.services.groq_client import groq_client
    with patch.object(groq_client, "generate", new_callable=AsyncMock) as mock:
        # Default: return a simple count query
        mock.return_value = '{"sql": "SELECT COUNT(*) FROM users", "explanation": "Count users", "confidence": 0.9}'
        yield mock


@pytest.fixture
def mock_redis():
    try:
        from fakeredis import FakeAsyncRedis
    except ImportError:
        pytest.skip("fakeredis not installed")
    return FakeAsyncRedis()


@pytest.fixture
def mock_qdrant():
    with patch("app.services.schema_discovery.get_cached_schema", new_callable=AsyncMock) as mock:
        mock.return_value = {
            "database": "test_db",
            "db_type": "sqlite",
            "tables": [
                {"name": "users", "estimated_rows": 100},
                {"name": "orders", "estimated_rows": 500},
                {"name": "products", "estimated_rows": 50},
            ],
        }
        yield mock



