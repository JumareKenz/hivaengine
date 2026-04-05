"""
Provision new platform organizations with API keys.
Run from: /opt/hiva/services/ai/chatbot_platform/
Usage:  venv/bin/python scripts/provision_users.py
"""

import asyncio
import hashlib
import secrets
import sys
import uuid
from datetime import datetime, timezone

import bcrypt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DATABASE_URL = "postgresql+asyncpg://hiva:hiva_secret@localhost:5432/chatbot_platform"

USERS = [
    {
        "name": "EnRich DLP",
        "slug": "enrich-dlp",
        "state_code": "ENRICH",
        "contact_email": "admin@care.org",
        "max_chatbots": 10,
        "password": "anypassword",
    },
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def generate_api_key() -> tuple[str, str, str]:
    """Return (raw_key, prefix, key_hash)."""
    raw_key = f"cp_{secrets.token_urlsafe(32)}"
    prefix = raw_key[:10]
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    return raw_key, prefix, key_hash


async def org_exists(db: AsyncSession, slug: str, email: str) -> bool:
    from sqlalchemy import text
    row = await db.execute(
        text("SELECT id FROM organizations WHERE slug = :slug OR contact_email = :email"),
        {"slug": slug, "email": email},
    )
    return row.first() is not None


# ---------------------------------------------------------------------------
# Main provisioning
# ---------------------------------------------------------------------------

async def provision():
    engine = create_async_engine(DATABASE_URL, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.utcnow()  # naive UTC — matches TIMESTAMP columns in schema
    results = []

    async with session_factory() as db:
        for spec in USERS:
            # Idempotency guard
            if await org_exists(db, spec["slug"], spec["contact_email"]):
                print(f"[SKIP] '{spec['name']}' already exists — skipping.")
                continue

            org_id = uuid.uuid4()
            raw_key, prefix, key_hash = generate_api_key()
            api_key_id = uuid.uuid4()

            from sqlalchemy import text

            # Hash password if provided
            password_hash = None
            if spec.get("password"):
                password_hash = bcrypt.hashpw(spec["password"].encode(), bcrypt.gensalt()).decode()

            # Insert organization
            await db.execute(
                text("""
                    INSERT INTO organizations
                        (id, name, slug, state_code, contact_email, password_hash,
                         is_active, plan_id, max_chatbots, created_at, updated_at)
                    VALUES
                        (:id, :name, :slug, :state_code, :contact_email, :password_hash,
                         true, NULL, :max_chatbots, :now, :now)
                """),
                {
                    "id": str(org_id),
                    "name": spec["name"],
                    "slug": spec["slug"],
                    "state_code": spec["state_code"],
                    "contact_email": spec["contact_email"],
                    "password_hash": password_hash,
                    "max_chatbots": spec["max_chatbots"],
                    "now": now,
                },
            )

            # Insert API key
            await db.execute(
                text("""
                    INSERT INTO api_keys
                        (id, organization_id, key_hash, key_prefix,
                         label, is_active, expires_at, last_used_at, created_at)
                    VALUES
                        (:id, :org_id, :key_hash, :prefix,
                         'default', true, NULL, NULL, :now)
                """),
                {
                    "id": str(api_key_id),
                    "org_id": str(org_id),
                    "key_hash": key_hash,
                    "prefix": prefix,
                    "now": now,
                },
            )

            await db.commit()

            results.append({
                "name": spec["name"],
                "org_id": str(org_id),
                "state_code": spec["state_code"],
                "contact_email": spec["contact_email"],
                "api_key": raw_key,
                "api_key_prefix": prefix,
                "password": spec.get("password"),
            })
            print(f"[OK]   '{spec['name']}' provisioned.")

    await engine.dispose()
    return results


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def print_credentials(results: list[dict]):
    if not results:
        return

    border = "=" * 68
    print(f"\n{border}")
    print("  HIVA CHATBOT PLATFORM — NEW USER CREDENTIALS")
    print(f"  Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    print(border)

    for i, r in enumerate(results, 1):
        print(f"\n  User {i}: {r['name']}")
        print(f"  {'─' * 60}")
        print(f"  Email        : {r['contact_email']}")
        print(f"  State Code   : {r['state_code']}")
        print(f"  Org ID       : {r['org_id']}")
        print(f"  API Key      : {r['api_key']}")
        print(f"  Key Prefix   : {r['api_key_prefix']}")
        if r.get("password"):
            print(f"  Password     : {r['password']}")
        print()
        print(f"  Login (Bearer token auth):")
        print(f"    POST /api/v1/agency/auth/login")
        print(f"    {{\"state_code\": \"{r['state_code']}\", \"email\": \"{r['contact_email']}\", \"password\": \"{r.get('password', '<any>')}\"}}")
        print()
        print(f"  Programmatic access (API key auth):")
        print(f"    X-API-Key: {r['api_key']}")

    print(f"\n{border}")
    print("  Store the API keys securely — they cannot be recovered.")
    print(border)


if __name__ == "__main__":
    results = asyncio.run(provision())
    print_credentials(results)
    sys.exit(0)
