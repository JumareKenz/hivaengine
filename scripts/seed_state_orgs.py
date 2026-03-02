"""
Seed script: Insert 9 Nigerian state health insurance organizations.

State code convention: extracted from email domain by frontend
  e.g., admin@osun.gov.ng -> state_code sent as 'osun' -> uppercased to 'OSUN'

Run:
  python /opt/hiva/scripts/seed_state_orgs.py
"""

import uuid
import secrets
from datetime import datetime, timezone

import psycopg2

DB_CONFIG = {
    "host": "localhost",
    "port": 5432,
    "dbname": "hiva_db",
    "user": "hiva",
    "password": "hiva_secret",
}

# 9 states in scope: Osun, Zamfara, Adamawa, Kogi, Sokoto, Rivers, FCT, Kaduna, Kano
# state_code = uppercase of email domain segment (matches frontend extraction logic)
# frontend: admin@osun.gov.ng -> 'osun' -> .upper() -> 'OSUN'
STATE_ORGS = [
    {
        "name": "Osun State Health Insurance Agency (OHIS)",
        "slug": "osun-state",
        "state_code": "OSUN",
        "contact_email": "admin@osun.gov.ng",
        "domain": "osun",
    },
    {
        "name": "Zamfara State Community Health and Medical Emergency Agency (ZAMCHEMA)",
        "slug": "zamfara-state",
        "state_code": "ZAMFARA",
        "contact_email": "admin@zamfara.gov.ng",
        "domain": "zamfara",
    },
    {
        "name": "Adamawa State Health Insurance Agency (ASHIA)",
        "slug": "adamawa-state",
        "state_code": "ADAMAWA",
        "contact_email": "admin@adamawa.gov.ng",
        "domain": "adamawa",
    },
    {
        "name": "Kogi State Health Insurance Scheme (KGSHIS)",
        "slug": "kogi-state",
        "state_code": "KOGI",
        "contact_email": "admin@kogi.gov.ng",
        "domain": "kogi",
    },
    {
        "name": "Sokoto State Health Insurance Agency (SSHIA)",
        "slug": "sokoto-state",
        "state_code": "SOKOTO",
        "contact_email": "admin@sokoto.gov.ng",
        "domain": "sokoto",
    },
    {
        "name": "Rivers State Health Insurance Agency (RSHIA)",
        "slug": "rivers-state",
        "state_code": "RIVERS",
        "contact_email": "admin@rivers.gov.ng",
        "domain": "rivers",
    },
    {
        "name": "FCT Health Insurance Scheme (FCTMOHSS)",
        "slug": "fct",
        "state_code": "FCT",
        "contact_email": "admin@fct.gov.ng",
        "domain": "fct",
    },
    {
        "name": "Kaduna State Health Insurance Authority (KADHA)",
        "slug": "kaduna-state",
        "state_code": "KADUNA",
        "contact_email": "admin@kaduna.gov.ng",
        "domain": "kaduna",
    },
    {
        "name": "Kano State Health Insurance Agency (KNHIA)",
        "slug": "kano-state",
        "state_code": "KANO",
        "contact_email": "admin@kano.gov.ng",
        "domain": "kano",
    },
]

UPSERT_SQL = """
INSERT INTO organizations (
    id, name, slug, state_code, contact_email,
    api_key, settings, is_active, max_chatbots,
    created_at, updated_at
)
VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, TRUE, 10,
    NOW(), NOW()
)
ON CONFLICT (slug) DO UPDATE SET
    state_code    = EXCLUDED.state_code,
    contact_email = EXCLUDED.contact_email,
    name          = EXCLUDED.name,
    is_active     = TRUE,
    max_chatbots  = 10,
    updated_at    = NOW()
RETURNING id, name, state_code, contact_email, slug;
"""

def generate_api_key(prefix: str) -> str:
    """Generate a readable API key: hiva_<state>_<random>."""
    token = secrets.token_hex(16)
    return f"hiva_{prefix}_{token}"


def seed():
    conn = psycopg2.connect(**DB_CONFIG)
    conn.autocommit = False
    cur = conn.cursor()

    print(f"\n{'='*70}")
    print("SEEDING 9 NIGERIAN STATE HEALTH INSURANCE ORGANIZATIONS")
    print(f"{'='*70}\n")

    seeded = []
    errors = []

    for org in STATE_ORGS:
        org_id = str(uuid.uuid4())
        api_key = generate_api_key(org["domain"])
        settings = "{}"

        try:
            cur.execute(UPSERT_SQL, (
                org_id,
                org["name"],
                org["slug"],
                org["state_code"],
                org["contact_email"],
                api_key,
                settings,
            ))
            row = cur.fetchone()
            seeded.append(row)
            print(f"  ✓ {row[2]:10s} | {row[3]:30s} | {row[1][:50]}")
        except Exception as e:
            errors.append((org["name"], str(e)))
            print(f"  ✗ ERROR seeding {org['name']}: {e}")
            conn.rollback()
            conn.autocommit = False

    if errors:
        conn.rollback()
        print(f"\n✗ {len(errors)} errors encountered — rolling back.")
        for name, err in errors:
            print(f"  - {name}: {err}")
    else:
        conn.commit()
        print(f"\n✓ Successfully seeded {len(seeded)} organizations.\n")

    cur.close()
    conn.close()
    return len(errors) == 0


def verify():
    """Print a final table of all state orgs in the DB."""
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    cur.execute("""
        SELECT state_code, contact_email, slug, is_active, max_chatbots
        FROM organizations
        WHERE state_code IS NOT NULL
        ORDER BY state_code;
    """)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    print(f"\n{'='*70}")
    print("VERIFICATION: State organizations in DB")
    print(f"{'='*70}")
    print(f"  {'STATE':10s} | {'EMAIL':30s} | {'SLUG':20s} | ACTIVE | MAX_BOT")
    print(f"  {'-'*10}-+-{'-'*30}-+-{'-'*20}-+--------+--------")
    for r in rows:
        print(f"  {str(r[0]):10s} | {str(r[1]):30s} | {str(r[2]):20s} |  {str(r[3]):5s} | {r[4]}")
    print(f"\n  Total: {len(rows)} state organization(s)\n")


if __name__ == "__main__":
    ok = seed()
    verify()
    exit(0 if ok else 1)
