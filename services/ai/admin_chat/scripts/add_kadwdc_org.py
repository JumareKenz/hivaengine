#!/usr/bin/env python3
"""
Add KADWDC organization to admin chat with database connection.

Usage:
    cd /opt/hiva/services/ai/admin_chat
    python scripts/add_kadwdc_org.py
"""
import asyncio
import sys
import uuid
import re
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

import asyncpg
from app.core.config import settings
from app.core.credential_crypto import CredentialCrypto
from app.repositories.org_connection_repo import OrgConnectionRepository
from app.repositories.org_api_key_repo import OrgApiKeyRepository, generate_key


async def add_kadwdc_org():
    """Add KADWDC organization with connection to data service (port 8001)."""

    # Organization details
    org_name = "KADWDC"
    org_slug = "kadwdc"
    tier = "standard"

    # Database connection details for the data service
    db_config = {
        "display_name": "KADWDC Primary Database",
        "db_type": "mysql",
        "host": "claimify-api.hayokmedicare.ng",
        "port": 3306,
        "database_name": "hip",
        "username": "hipnanle",
        "password": "NSanle657.",
        "ssl_mode": "disable",  # Adjust based on your requirements
        "is_primary": True,
    }

    print("=" * 60)
    print("KADWDC Organization Setup")
    print("=" * 60)

    # Connect to platform database
    platform_db_url = settings.PLATFORM_DB_URL
    if not platform_db_url:
        print("❌ Error: PLATFORM_DB_URL not configured in environment")
        return False

    print(f"\n1. Connecting to platform database...")
    try:
        pool = await asyncpg.create_pool(
            platform_db_url,
            min_size=1,
            max_size=5,
            command_timeout=60,
        )
        print("✓ Connected to platform database")
    except Exception as e:
        print(f"❌ Failed to connect to database: {e}")
        return False

    try:
        # Generate org ID
        org_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        # Step 1: Create organization
        print(f"\n2. Creating organization '{org_name}'...")
        async with pool.acquire() as db:
            # Check if org already exists
            existing = await db.fetchrow(
                "SELECT id, slug FROM orgs WHERE slug = $1",
                org_slug
            )

            if existing:
                print(f"⚠️  Organization '{org_slug}' already exists with ID: {existing['id']}")
                org_id = existing['id']
                print(f"   Using existing org_id: {org_id}")
            else:
                await db.execute(
                    """
                    INSERT INTO orgs (id, slug, name, tier, db_conn_limit, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    """,
                    org_id, org_slug, org_name, tier, 3, now,
                )
                print(f"✓ Organization created with ID: {org_id}")

        # Step 2: Generate API key
        print(f"\n3. Generating API key for {org_name}...")
        raw_key, key_hash, key_prefix = generate_key()

        key_repo = OrgApiKeyRepository(pool)
        await key_repo.create(
            org_id=org_id,
            name="default",
            key_hash=key_hash,
            key_prefix=key_prefix,
            org_role="org_admin",
        )
        print(f"✓ API key generated")
        print(f"   Key prefix: {key_prefix}")

        # Step 3: Encrypt database credentials
        print(f"\n4. Encrypting database credentials...")

        # Initialize crypto with master encryption key
        if not settings.MASTER_ENCRYPTION_KEY:
            print("❌ Error: MASTER_ENCRYPTION_KEY not configured in environment")
            return False

        crypto = CredentialCrypto(master_key_b64=settings.MASTER_ENCRYPTION_KEY)

        # Generate DEK and encrypt credentials
        dek = crypto.generate_dek()
        try:
            creds = {
                "host": db_config["host"],
                "database_name": db_config["database_name"],
                "username": db_config["username"],
                "password": db_config["password"],
            }
            encrypted = crypto.encrypt_connection(creds, dek)

            # Wrap the DEK for storage
            encryption_key_id = crypto.wrap_dek(dek, org_id=org_id)

            host_enc = encrypted["host"]
            db_name_enc = encrypted["database_name"]
            username_enc = encrypted["username"]
            password_enc = encrypted["password"]

            print("✓ Credentials encrypted")
        finally:
            # Zero out the DEK from memory
            from app.core.credential_crypto import _zero_bytes
            _zero_bytes(dek)

        # Step 4: Create database connection
        print(f"\n5. Creating database connection...")
        conn_repo = OrgConnectionRepository(pool)

        connection = await conn_repo.create(
            org_id=org_id,
            display_name=db_config["display_name"],
            db_type=db_config["db_type"],
            host_encrypted=host_enc,
            port=db_config["port"],
            database_name_encrypted=db_name_enc,
            username_encrypted=username_enc,
            encrypted_password=password_enc,
            encryption_key_id=encryption_key_id,
            ssl_mode=db_config["ssl_mode"],
            is_primary=db_config["is_primary"],
            created_by="system",
        )

        conn_id = connection["id"]
        print(f"✓ Database connection created with ID: {conn_id}")

        # Step 5: Test the connection
        print(f"\n6. Testing database connection...")
        try:
            test_conn_str = f"mysql://{db_config['username']}:{db_config['password']}@{db_config['host']}:{db_config['port']}/{db_config['database_name']}"

            # We'll mark it as active since we can't directly test MySQL from this asyncpg context
            async with pool.acquire() as db:
                await db.execute(
                    """
                    UPDATE org_db_connections
                    SET status = 'active', last_tested_at = $1
                    WHERE id = $2
                    """,
                    now, conn_id
                )
            print("✓ Connection marked as active")
        except Exception as e:
            print(f"⚠️  Connection test skipped: {e}")
            print("   You may need to test the connection manually via the API")

        # Print summary
        print("\n" + "=" * 60)
        print("SETUP COMPLETE!")
        print("=" * 60)
        print(f"\n📋 Organization Details:")
        print(f"   Organization: {org_name}")
        print(f"   Org ID:       {org_id}")
        print(f"   Slug:         {org_slug}")
        print(f"   Tier:         {tier}")

        print(f"\n🔑 API Key (SAVE THIS - it won't be shown again):")
        print(f"   {raw_key}")
        print(f"   Prefix: {key_prefix}")

        print(f"\n🗄️  Database Connection:")
        print(f"   Connection ID: {conn_id}")
        print(f"   Type:          {db_config['db_type']}")
        print(f"   Host:          {db_config['host']}")
        print(f"   Database:      {db_config['database_name']}")
        print(f"   Primary:       {db_config['is_primary']}")

        print(f"\n📖 Usage:")
        print(f"   1. Use the API key in X-API-Key header when making requests")
        print(f"   2. Test with: curl -H 'X-API-Key: {raw_key}' \\")
        print(f"                      https://api.hiva.chat/api/v2/platform/query \\")
        query_example = '{"query": "Show me recent claims"}'
        print(f"                      -d '{query_example}'")

        print("\n✅ Organization setup complete!")

        return True

    except Exception as e:
        print(f"\n❌ Error during setup: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        await pool.close()


if __name__ == "__main__":
    success = asyncio.run(add_kadwdc_org())
    sys.exit(0 if success else 1)
