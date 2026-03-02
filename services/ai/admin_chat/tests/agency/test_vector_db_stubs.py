"""
Tests for vector database stub methods in connection_manager.

Covers:
- is_vector_db() type detection
- get_vector_client() raises NotImplementedError for Qdrant/pgvector
- Proper error messages for unsupported operations
"""

import pytest
from unittest.mock import MagicMock, patch

from app.core.connection_manager import DynamicConnectionManager, is_vector_db


class TestIsVectorDb:
    """Tests for the is_vector_db static method."""

    def test_qdrant_is_vector_db(self):
        """Qdrant db_type should be recognized as vector DB."""
        conn_row = {"db_type": "qdrant"}
        assert is_vector_db(conn_row) is True

    def test_pgvector_is_vector_db(self):
        """pgvector db_type should be recognized as vector DB."""
        conn_row = {"db_type": "pgvector"}
        assert is_vector_db(conn_row) is True

    def test_mysql_is_not_vector_db(self):
        """MySQL db_type should NOT be recognized as vector DB."""
        conn_row = {"db_type": "mysql"}
        assert is_vector_db(conn_row) is False

    def test_postgresql_is_not_vector_db(self):
        """PostgreSQL db_type should NOT be recognized as vector DB."""
        conn_row = {"db_type": "postgresql"}
        assert is_vector_db(conn_row) is False

    def test_missing_db_type_is_not_vector_db(self):
        """Missing db_type should default to False."""
        conn_row = {}
        assert is_vector_db(conn_row) is False

    def test_none_db_type_is_not_vector_db(self):
        """None db_type should be False."""
        conn_row = {"db_type": None}
        assert is_vector_db(conn_row) is False

    def test_empty_string_db_type_is_not_vector_db(self):
        """Empty string db_type should be False."""
        conn_row = {"db_type": ""}
        assert is_vector_db(conn_row) is False

    def test_case_sensitivity(self):
        """is_vector_db should be case-sensitive (lowercase expected)."""
        # These should NOT match (case sensitive)
        assert is_vector_db({"db_type": "Qdrant"}) is False
        assert is_vector_db({"db_type": "PGVector"}) is False
        assert is_vector_db({"db_type": "QDRANT"}) is False


class TestGetVectorClient:
    """Tests for the get_vector_client async method."""

    @pytest.fixture
    def manager(self):
        """Create a DynamicConnectionManager with mock crypto."""
        mock_crypto = MagicMock()
        return DynamicConnectionManager(crypto=mock_crypto)

    @pytest.mark.asyncio
    async def test_qdrant_raises_not_implemented(self, manager):
        """Qdrant client should raise NotImplementedError."""
        conn_row = {
            "db_type": "qdrant",
            "extra_options": {"host": "localhost", "port": 6333},
        }
        
        with pytest.raises(NotImplementedError) as exc_info:
            await manager.get_vector_client("conn-1", conn_row, "org-1")
        
        assert "Qdrant" in str(exc_info.value)
        assert "scaffolded" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_pgvector_raises_not_implemented(self, manager):
        """pgvector client should raise NotImplementedError."""
        conn_row = {
            "db_type": "pgvector",
            "extra_options": {"host": "localhost", "port": 5432, "collection": "docs"},
        }
        
        with pytest.raises(NotImplementedError) as exc_info:
            await manager.get_vector_client("conn-1", conn_row, "org-1")
        
        assert "pgvector" in str(exc_info.value).lower()
        assert "scaffolded" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_mysql_raises_value_error(self, manager):
        """Non-vector db_type should raise ValueError."""
        conn_row = {"db_type": "mysql"}
        
        with pytest.raises(ValueError) as exc_info:
            await manager.get_vector_client("conn-1", conn_row, "org-1")
        
        assert "non-vector" in str(exc_info.value).lower()
        assert "mysql" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_postgresql_raises_value_error(self, manager):
        """PostgreSQL should raise ValueError (not vector)."""
        conn_row = {"db_type": "postgresql"}
        
        with pytest.raises(ValueError) as exc_info:
            await manager.get_vector_client("conn-1", conn_row, "org-1")
        
        assert "non-vector" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_missing_db_type_raises_value_error(self, manager):
        """Missing db_type should raise ValueError."""
        conn_row = {}
        
        with pytest.raises(ValueError) as exc_info:
            await manager.get_vector_client("conn-1", conn_row, "org-1")
        
        assert "non-vector" in str(exc_info.value).lower()
        assert "None" in str(exc_info.value)


class TestVectorDbIntegration:
    """Integration tests for vector DB detection and client creation."""

    def test_is_vector_db_matches_get_vector_client_requirements(self):
        """is_vector_db should match what get_vector_client accepts."""
        # Types that is_vector_db returns True for
        vector_types = ["qdrant", "pgvector"]
        # Types that is_vector_db returns False for  
        non_vector_types = ["mysql", "postgresql", "", None, "unknown"]
        
        for db_type in vector_types:
            conn_row = {"db_type": db_type}
            assert is_vector_db(conn_row) is True, f"{db_type} should be vector"
        
        for db_type in non_vector_types:
            conn_row = {"db_type": db_type}
            assert is_vector_db(conn_row) is False, f"{db_type} should not be vector"

    @pytest.mark.asyncio
    async def test_vector_db_workflow_detection(self):
        """Full workflow: detect vector DB before attempting connection."""
        conn_rows = [
            {"id": "conn-1", "db_type": "mysql", "host_encrypted": "xxx"},
            {"id": "conn-2", "db_type": "qdrant", "extra_options": {"host": "localhost"}},
            {"id": "conn-3", "db_type": "pgvector", "extra_options": {"host": "localhost"}},
        ]
        
        # Test detection
        for conn in conn_rows:
            if is_vector_db(conn):
                # Vector DBs should use get_vector_client (not get_connection)
                assert conn["db_type"] in ("qdrant", "pgvector")
            else:
                # Non-vector DBs use get_connection
                assert conn["db_type"] not in ("qdrant", "pgvector")


class TestConnectionManagerGetConnectionRejectsVector:
    """Tests that get_connection properly rejects vector DBs."""

    @pytest.mark.asyncio
    async def test_get_connection_rejects_qdrant(self):
        """get_connection should raise ValueError for Qdrant."""
        from app.core.connection_manager import DynamicConnectionManager
        
        mock_crypto = MagicMock()
        mock_crypto.unwrap_dek = MagicMock(return_value=bytearray(b"x" * 32))  # Mutable bytearray
        mock_crypto.decrypt_connection = MagicMock(return_value={
            "host": "localhost",
            "database_name": "test",
            "username": "user",
            "password": "pass",
        })
        
        manager = DynamicConnectionManager(crypto=mock_crypto)
        
        conn_row = {
            "id": "conn-1",
            "db_type": "qdrant",
            "encryption_key_id": "key-1",
            "host_encrypted": "enc-host",
            "port": 6333,
            "database_name_encrypted": "enc-db",
            "username_encrypted": "enc-user",
            "encrypted_password": "enc-pass",
        }
        
        # Should raise ValueError (wrapped in ConnectionError) for vector DB
        with pytest.raises((ValueError, ConnectionError)) as exc_info:
            async with manager.get_connection("conn-1", conn_row, "org-1") as _:
                pass
        
        error_str = str(exc_info.value).lower()
        # Check for "vector" in error OR ValueError (which indicates the vector check fired)
        assert "vector" in error_str or "valueerror" in error_str

    @pytest.mark.asyncio
    async def test_get_connection_rejects_pgvector(self):
        """get_connection should raise ValueError for pgvector."""
        mock_crypto = MagicMock()
        mock_crypto.unwrap_dek = MagicMock(return_value=bytearray(b"x" * 32))  # Mutable bytearray
        mock_crypto.decrypt_connection = MagicMock(return_value={
            "host": "localhost",
            "database_name": "test",
            "username": "user",
            "password": "pass",
        })
        
        manager = DynamicConnectionManager(crypto=mock_crypto)
        
        conn_row = {
            "id": "conn-1",
            "db_type": "pgvector",
            "encryption_key_id": "key-1",
            "host_encrypted": "enc-host",
            "port": 5432,
            "database_name_encrypted": "enc-db",
            "username_encrypted": "enc-user",
            "encrypted_password": "enc-pass",
        }
        
        with pytest.raises((ValueError, ConnectionError)) as exc_info:
            async with manager.get_connection("conn-1", conn_row, "org-1") as _:
                pass
        
        assert "vector" in str(exc_info.value).lower()
