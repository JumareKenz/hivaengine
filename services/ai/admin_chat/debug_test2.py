import asyncio
import tempfile
import time
from unittest.mock import AsyncMock, MagicMock, patch
import aiosqlite
from app.core.universal_nl2sql import UniversalNL2SQLEngine
from app.core.connection_manager import DynamicConnectionManager

async def main():
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    import os
    os.close(fd)
    conn = await aiosqlite.connect(path)
    await conn.execute("CREATE TABLE users (id INT)")
    await conn.execute("INSERT INTO users VALUES (1)")
    await conn.commit()
    await conn.close()

    mgr = DynamicConnectionManager(crypto=MagicMock(), max_pools_per_org=5)
    conn_row = {
        'id': 'test-conn-001',
        'org_id': 'test-org-001',
        'display_name': 'Test SQLite DB',
        'db_type': 'sqlite',
        'host_encrypted': 'localhost',
        'port': 0,
        'database_name_encrypted': path,
        'username_encrypted': 'test',
        'encrypted_password': 'test',
        'encryption_key_id': 'test-key',
        'ssl_mode': 'disable',
        'is_primary': True,
        'status': 'active',
    }
    
    with patch('app.services.groq_client.groq_client.generate', new_callable=AsyncMock) as mock_groq:
        mock_groq.side_effect = [
            '{"sql": "SELECT * FROM fake_table_1", "explanation": "bad1", "confidence": 0.5}',
            '{"sql": "SELECT * FROM fake_table_2", "explanation": "bad2", "confidence": 0.5}',
            '{"sql": "SELECT * FROM fake_table_3", "explanation": "bad3", "confidence": 0.5}',
        ]
        with patch('app.repositories.org_connection_repo.OrgConnectionRepository.get_by_id', new_callable=AsyncMock, return_value=conn_row), \
             patch('app.services.schema_discovery.get_cached_schema', new_callable=AsyncMock, return_value={"tables": []}):
            pool = MagicMock()
            pool.acquire = MagicMock()
            engine = UniversalNL2SQLEngine(
                platform_pool=pool,
                connection_manager=mgr,
                crypto=MagicMock(),
            )
            t0 = time.monotonic()
            result = await engine.run(
                query='How many users?',
                org_id='test-org-001',
                connection_id=conn_row['id'],
            )
            print(f'Result success: {result.success}, time: {time.monotonic() - t0:.2f}s')
            print(f'Mock calls: {mock_groq.call_count}')
    os.unlink(path)

asyncio.run(main())
