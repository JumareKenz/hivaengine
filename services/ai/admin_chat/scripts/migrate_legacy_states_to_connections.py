#!/usr/bin/env python3
"""
One-time migration: create hidden "Legacy State DB (HIP)" connection rows for
every state defined in config/states.yaml, pointing at the shared HIP MySQL.

Run instructions
────────────────
  # From the admin_chat directory:
  cd /opt/hiva/services/ai/admin_chat

  # Ensure env vars are set (or .env file loaded):
  export PLATFORM_DB_URL="postgresql://user:pass@host:5432/hiva_platform"
  export MASTER_ENCRYPTION_KEY="<32-byte base64 key>"
  export ANALYTICS_DB_HOST="claimify-api.hayokmedicare.ng"
  export ANALYTICS_DB_PORT="3306"
  export ANALYTICS_DB_NAME="hip"
  export ANALYTICS_DB_USER="hipnanle"
  export ANALYTICS_DB_PASSWORD="..."

  # Dry-run (print what would be created, no writes):
  python3 scripts/migrate_legacy_states_to_connections.py --dry-run

  # Live run:
  python3 scripts/migrate_legacy_states_to_connections.py

Idempotency
───────────
The script checks for an existing row with:
  org_id = <state_code>  AND  display_name = 'Legacy State DB (HIP)'  AND  is_hidden = TRUE
If found, it skips creation (safe to re-run).

is_hidden flag
──────────────
Hidden connections are excluded from GET /api/v1/agency/connections list but are
still used by the legacy NL-to-SQL pipeline and monitored by the health checker.
Requires Alembic migration 002_add_health_columns to be applied first.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

# Allow running as standalone script (adjust sys.path)
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


async def main(dry_run: bool = False) -> None:
    # ── Load env ───────────────────────────────────────────────────────────────
    from dotenv import load_dotenv

    env_path = ROOT.parent / ".env"
    if env_path.exists():
        load_dotenv(env_path)
    else:
        load_dotenv()

    platform_db_url = os.environ.get("PLATFORM_DB_URL")
    master_key_b64 = os.environ.get("MASTER_ENCRYPTION_KEY")

    hip_host = os.environ.get("ANALYTICS_DB_HOST", "claimify-api.hayokmedicare.ng")
    hip_port = int(os.environ.get("ANALYTICS_DB_PORT", "3306"))
    hip_db = os.environ.get("ANALYTICS_DB_NAME", "hip")
    hip_user = os.environ.get("ANALYTICS_DB_USER", "")
    hip_pass = os.environ.get("ANALYTICS_DB_PASSWORD", "")

    if not platform_db_url:
        print("ERROR: PLATFORM_DB_URL not set", file=sys.stderr)
        sys.exit(1)
    if not master_key_b64:
        print("ERROR: MASTER_ENCRYPTION_KEY not set", file=sys.stderr)
        sys.exit(1)
    if not hip_user or not hip_pass:
        print("ERROR: ANALYTICS_DB_USER / ANALYTICS_DB_PASSWORD not set", file=sys.stderr)
        sys.exit(1)

    # ── Load states ────────────────────────────────────────────────────────────
    import yaml

    states_yaml = ROOT / "config" / "states.yaml"
    if not states_yaml.exists():
        print(f"ERROR: states config not found at {states_yaml}", file=sys.stderr)
        sys.exit(1)

    with open(states_yaml) as f:
        raw = yaml.safe_load(f)
    states = raw.get("states", {})
    print(f"Found {len(states)} states: {', '.join(states.keys())}")

    # ── Connect to platform DB ─────────────────────────────────────────────────
    import asyncpg

    pool = await asyncpg.create_pool(platform_db_url, min_size=1, max_size=2)

    # ── Init crypto ────────────────────────────────────────────────────────────
    from app.core.credential_crypto import CredentialCrypto

    crypto = CredentialCrypto(master_key_b64=master_key_b64)

    # ── Process each state ─────────────────────────────────────────────────────
    created = 0
    skipped = 0

    for state_code, state_data in states.items():
        org_id = state_code  # State code is used as org_id in legacy setup
        display_name = "Legacy State DB (HIP)"

        # Check idempotency
        async with pool.acquire() as db:
            existing = await db.fetchrow(
                """
                SELECT id FROM org_db_connections
                WHERE org_id = $1
                  AND display_name = $2
                  AND is_hidden = TRUE
                LIMIT 1
                """,
                org_id,
                display_name,
            )

        if existing:
            print(f"  SKIP  {state_code}: hidden legacy row already exists (id={existing['id']})")
            skipped += 1
            continue

        if dry_run:
            print(f"  DRY   {state_code}: would create hidden legacy connection")
            created += 1
            continue

        # Encrypt credentials
        dek = crypto.generate_dek()
        try:
            encrypted = crypto.encrypt_connection(
                {
                    "host": hip_host,
                    "database_name": hip_db,
                    "username": hip_user,
                    "password": hip_pass,
                },
                dek,
            )
            key_id = crypto.wrap_dek(dek, org_id)
        finally:
            # Zero DEK
            dek[:] = b"\x00" * len(dek)

        conn_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        async with pool.acquire() as db:
            await db.execute(
                """
                INSERT INTO org_db_connections (
                    id, org_id, display_name, db_type,
                    host_encrypted, port,
                    database_name_encrypted, username_encrypted, encrypted_password,
                    encryption_key_id, ssl_mode,
                    is_primary, is_hidden, status,
                    created_by, created_at, updated_at
                ) VALUES (
                    $1,$2,$3,'mysql',
                    $4,$5,
                    $6,$7,$8,
                    $9,'disable',
                    FALSE, TRUE, 'active',
                    'migration_script',$10,$10
                )
                """,
                conn_id, org_id, display_name,
                encrypted["host"], hip_port,
                encrypted["database_name"], encrypted["username"], encrypted["password"],
                key_id,
                now,
            )

        print(
            f"  CREATE {state_code}: id={conn_id} "
            f"(org={org_id}, db={hip_db}@{hip_host}:{hip_port})"
        )
        created += 1

    await pool.close()

    mode = "[DRY RUN] " if dry_run else ""
    print(f"\n{mode}Done: {created} created, {skipped} skipped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Migrate legacy state connections to org_db_connections table"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be created without making any DB changes",
    )
    args = parser.parse_args()
    asyncio.run(main(dry_run=args.dry_run))
