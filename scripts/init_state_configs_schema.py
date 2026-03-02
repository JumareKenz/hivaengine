#!/usr/bin/env python3
"""
Database Migration Script for State Configs (Fix 5).

Creates the shared_cache schema and state_configs table in PostgreSQL.
Run this before deploying the new state config service.
"""

import asyncio
import os
import sys

# Add parent to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'services', 'ai'))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


async def init_schema():
    """Initialize the state_configs schema and table."""
    
    # Get database URL from environment or use default
    database_url = os.getenv(
        'POSTGRES_URL',
        'postgresql+asyncpg://hiva:hiva_dev_password@localhost:5432/hiva_shared'
    )
    
    print(f"Connecting to database...")
    engine = create_async_engine(database_url, echo=False)
    
    async with engine.begin() as conn:
        # Create schema
        print("Creating shared_cache schema...")
        await conn.execute(text("CREATE SCHEMA IF NOT EXISTS shared_cache"))
        
        # Create table
        print("Creating state_configs table...")
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS shared_cache.state_configs (
                state_code VARCHAR(10) PRIMARY KEY,
                kb_id VARCHAR(50) NOT NULL,
                kb_name VARCHAR(100) NOT NULL,
                greeting_message VARCHAR(500),
                custom_instructions VARCHAR(2000),
                allowed_topics JSONB DEFAULT '[]'::jsonb,
                contact_info VARCHAR(200),
                min_evidence_score VARCHAR(10) DEFAULT '0.3',
                min_evidence_count INTEGER DEFAULT 1,
                feature_flags JSONB DEFAULT '{}'::jsonb,
                is_active BOOLEAN DEFAULT true,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_by VARCHAR(100),
                version INTEGER DEFAULT 1
            )
        """))
        
        # Create index for active lookups
        await conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_state_configs_active 
            ON shared_cache.state_configs (state_code, is_active)
        """))
        
        # Insert sample configs for testing
        print("Inserting sample state configs...")
        sample_configs = [
            {
                'state_code': 'osun',
                'kb_id': 'osun_kb',
                'kb_name': 'Osun Health Insurance Scheme',
                'greeting_message': 'Hello! Welcome to Osun Health Insurance.',
                'contact_info': 'oshia@osun.gov.ng'
            },
            {
                'state_code': 'zamfara',
                'kb_id': 'zamfara_kb',
                'kb_name': 'Zamfara Health Insurance',
                'greeting_message': 'Welcome to Zamfara Health Insurance Agency.',
                'contact_info': 'zamchema@zamfara.gov.ng'
            },
            {
                'state_code': 'kano',
                'kb_id': 'kano_kb',
                'kb_name': 'Kano State Health',
                'greeting_message': 'Hello! I am HIVA, your Kano health assistant.',
                'contact_info': 'kschema@kano.gov.ng'
            }
        ]
        
        for config in sample_configs:
            await conn.execute(text("""
                INSERT INTO shared_cache.state_configs 
                (state_code, kb_id, kb_name, greeting_message, contact_info, updated_by)
                VALUES (:state_code, :kb_id, :kb_name, :greeting_message, :contact_info, 'migration_script')
                ON CONFLICT (state_code) DO UPDATE SET
                    kb_id = EXCLUDED.kb_id,
                    kb_name = EXCLUDED.kb_name,
                    greeting_message = EXCLUDED.greeting_message,
                    contact_info = EXCLUDED.contact_info,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = CURRENT_TIMESTAMP,
                    version = shared_cache.state_configs.version + 1
            """), config)
        
        print("✅ Schema and sample data created successfully!")
        
        # Verify
        result = await conn.execute(text(
            "SELECT COUNT(*) FROM shared_cache.state_configs WHERE is_active = true"
        ))
        count = result.scalar()
        print(f"   Active state configs: {count}")
    
    await engine.dispose()
    print("\n✅ Database migration complete!")
    print("   You can now deploy the state config service.")


if __name__ == "__main__":
    try:
        asyncio.run(init_schema())
    except Exception as e:
        print(f"❌ Migration failed: {e}")
        sys.exit(1)
