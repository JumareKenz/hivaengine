#!/usr/bin/env python3
"""
Create a portal user for KADWDC organization.

Usage:
    python3 scripts/create_kadwdc_user.py
"""
import asyncio
import sys
import uuid
import hashlib
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import asyncpg
from app.core.config import settings


def hash_password(password: str) -> str:
    """Simple SHA-256 password hash (upgrade to bcrypt for production)."""
    return hashlib.sha256(password.encode()).hexdigest()


async def create_user():
    """Create a portal user for KADWDC."""

    # User details
    org_id = 'a574cd39-19f4-4690-a493-627aa71e11fc'  # KADWDC org
    email = 'admin@kadwdc.gov.ng'  # You can change this
    password = 'kaduna2026'
    display_name = 'KADWDC Administrator'

    print('=' * 60)
    print('Creating KADWDC Portal User')
    print('=' * 60)

    pool = await asyncpg.create_pool(
        settings.PLATFORM_DB_URL,
        min_size=1,
        max_size=2,
    )

    try:
        user_id = str(uuid.uuid4())
        password_hash = hash_password(password)
        now = datetime.now(timezone.utc)

        async with pool.acquire() as db:
            # Check if user already exists
            existing = await db.fetchrow(
                'SELECT id, email FROM portal_users WHERE LOWER(email) = LOWER($1)',
                email
            )

            if existing:
                print(f'⚠️  User already exists: {existing["email"]}')
                print(f'   User ID: {existing["id"]}')

                # Update password
                await db.execute(
                    """UPDATE portal_users
                       SET password_hash = $1, updated_at = $2
                       WHERE id = $3""",
                    password_hash, now, existing['id']
                )
                print(f'✓ Password updated')
                user_id = existing['id']
            else:
                # Create new user
                await db.execute(
                    """
                    INSERT INTO portal_users (
                        id, org_id, email, display_name,
                        password_hash, is_active, created_at, updated_at
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $7)
                    """,
                    user_id, org_id, email, display_name,
                    password_hash, True, now
                )
                print(f'✓ User created')

        print('\n' + '=' * 60)
        print('USER CREATED SUCCESSFULLY!')
        print('=' * 60)
        print(f'\n📧 Email:    {email}')
        print(f'🔒 Password: {password}')
        print(f'👤 Name:     {display_name}')
        print(f'🆔 User ID:  {user_id}')
        print(f'🏢 Org ID:   {org_id}')

        print('\n' + '=' * 60)
        print('LOGIN ENDPOINT')
        print('=' * 60)
        print('\nPOST https://api.hiva.chat/api/v1/portal/auth/login')
        print('Content-Type: application/json')
        print()
        print(f'{{"email": "{email}", "password": "{password}"}}')

        return True

    except Exception as e:
        print(f'\n❌ Error: {e}')
        import traceback
        traceback.print_exc()
        return False
    finally:
        await pool.close()


if __name__ == '__main__':
    success = asyncio.run(create_user())
    sys.exit(0 if success else 1)
