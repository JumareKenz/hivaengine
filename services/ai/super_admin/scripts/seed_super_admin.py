#!/usr/bin/env python3
"""
Seed script: create the first (root) super admin account.

Usage:
    cd /opt/hiva/services/ai/super_admin
    SUPER_ADMIN_JWT_SECRET=<secret> \
    python scripts/seed_super_admin.py \
        --email admin@hiva.chat \
        --name "HIVA Root Admin" \
        --password <strong-password>

Environment:
    DATABASE_URL_SYNC  PostgreSQL connection string (sync, defaults to chatbot_platform)
    SUPER_ADMIN_JWT_SECRET  HS256 signing secret
"""

import argparse
import os
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create root super admin account")
    parser.add_argument("--email", required=True, help="Admin email address")
    parser.add_argument("--name", default="Root Admin", help="Display name")
    parser.add_argument("--password", required=True, help="Password (min 10 chars)")
    parser.add_argument(
        "--db-url",
        default=os.environ.get(
            "DATABASE_URL_SYNC",
            "postgresql://hiva:hiva_secret@localhost:5432/chatbot_platform",
        ),
        help="Sync PostgreSQL URL",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    if len(args.password) < 10:
        print("ERROR: Password must be at least 10 characters", file=sys.stderr)
        sys.exit(1)

    # Run Alembic migrations first
    import subprocess
    migration_result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        capture_output=True, text=True,
    )
    if migration_result.returncode != 0:
        print("Migration warning:", migration_result.stderr[:500], file=sys.stderr)
    else:
        print("✓ Migrations applied")

    import bcrypt
    import psycopg2

    password_hash = bcrypt.hashpw(args.password.encode(), bcrypt.gensalt(rounds=12)).decode()

    conn = psycopg2.connect(args.db_url)
    cur = conn.cursor()

    cur.execute("SELECT id, email, is_root FROM super_admins WHERE email = %s", (args.email.lower(),))
    existing = cur.fetchone()
    if existing:
        print(f"INFO: Admin '{args.email}' already exists (id={existing[0]}, root={existing[2]})")
        print("      Run with a different email to create an additional admin.")
        conn.close()
        return

    admin_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    cur.execute(
        """INSERT INTO super_admins
           (id, email, name, password_hash, is_active, is_root, created_at, updated_at)
           VALUES (%s, %s, %s, %s, true, true, %s, %s)""",
        (admin_id, args.email.lower(), args.name, password_hash, now, now),
    )
    conn.commit()
    conn.close()

    print(f"""
✓ Root super admin created:
  ID:     {admin_id}
  Email:  {args.email.lower()}
  Name:   {args.name}
  Root:   yes

Login:
  curl -X POST http://localhost:8600/api/v1/admin/auth/login \\
    -H 'Content-Type: application/json' \\
    -d '{{"email": "{args.email.lower()}", "password": "<your-password>"}}'
""")


if __name__ == "__main__":
    main()
