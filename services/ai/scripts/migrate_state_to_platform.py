#!/usr/bin/env python3
"""
Migrate a state-specific RAG chatbot into the multi-tenant chatbot platform.

Usage:
    python3 scripts/migrate_state_to_platform.py --state zamfara
    python3 scripts/migrate_state_to_platform.py --state zamfara --dry-run
    python3 scripts/migrate_state_to_platform.py --all
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

PLATFORM_URL = os.getenv("PLATFORM_URL", "http://localhost:8400")
PLATFORM_KEY = os.getenv("PLATFORM_ADMIN_KEY", "oshis-platform-admin-key-2025")
TIMEOUT = 60.0

# State definitions: state_code, display name, docs directory, config path
STATES = {
    "zamfara": {
        "state_code": "ZAM",
        "name": "Zamfara State Health Insurance (ZAMCHEMA)",
        "contact_email": "admin@zamchema.gov.ng",
        "docs_dirs": [
            "zamfara_rag/data/raw_docs",
        ],
        "config_path": "app/state_configs/zamfara.json",
    },
    "kano": {
        "state_code": "KAN",
        "name": "Kano State Health Insurance Agency",
        "contact_email": "admin@kano-shia.gov.ng",
        "docs_dirs": [],
        "config_path": "app/state_configs/kano.json",
    },
    "adamawa": {
        "state_code": "ADM",
        "name": "Adamawa State Health Insurance Agency",
        "contact_email": "admin@adamawa-shia.gov.ng",
        "docs_dirs": [],
        "config_path": None,
    },
    "fct": {
        "state_code": "FCT",
        "name": "FCT Health Insurance Agency",
        "contact_email": "admin@fct-shia.gov.ng",
        "docs_dirs": [],
        "config_path": None,
    },
    "kogi": {
        "state_code": "KOG",
        "name": "Kogi State Health Insurance Agency",
        "contact_email": "admin@kogi-shia.gov.ng",
        "docs_dirs": [],
        "config_path": None,
    },
    "osun": {
        "state_code": "OSUN",
        "name": "Osun State Health Insurance Scheme",
        "contact_email": "admin@oshis.gov.ng",
        "docs_dirs": [],
        "config_path": None,
        "skip": True,  # Already migrated
    },
    "rivers": {
        "state_code": "RIV",
        "name": "Rivers State Health Insurance Agency",
        "contact_email": "admin@rivers-shia.gov.ng",
        "docs_dirs": [],
        "config_path": None,
    },
    "sokoto": {
        "state_code": "SOK",
        "name": "Sokoto State Health Insurance Agency",
        "contact_email": "admin@sokoto-shia.gov.ng",
        "docs_dirs": [],
        "config_path": None,
    },
    "kaduna": {
        "state_code": "KAD",
        "name": "Kaduna State Health Insurance Agency",
        "contact_email": "admin@kaduna-shia.gov.ng",
        "docs_dirs": [],
        "config_path": None,
    },
}

AI_DIR = Path(__file__).resolve().parent.parent


def load_state_config(state_key: str) -> dict:
    """Load state-specific config (greeting, domain keywords, etc.)."""
    info = STATES[state_key]
    config_path = info.get("config_path")
    if config_path:
        full = AI_DIR / config_path
        if full.exists():
            with open(full) as f:
                return json.load(f)
    # Default config for states without a JSON config
    return {
        "greeting_message": f"Hello! I'm here to help you with {info['name']}. How can I assist you?",
        "refusal_message": "I don't have information on that topic.",
        "allowed_topics": ["enrollment", "benefits", "eligibility", "claims", "providers", "coverage"],
        "custom_instructions": f"You are a helpful assistant for {info['name']}.",
    }


def get_doc_files(state_key: str) -> list[Path]:
    """Collect all document files for a state."""
    info = STATES[state_key]
    files = []
    for d in info["docs_dirs"]:
        full_dir = AI_DIR / d
        if full_dir.is_dir():
            for f in full_dir.iterdir():
                if f.is_file() and f.suffix.lower() in {".pdf", ".docx", ".txt", ".csv", ".html", ".md"}:
                    files.append(f)
    return files


# MIME type mapping
MIME_MAP = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".html": "text/html",
    ".md": "text/plain",
}


def migrate_state(state_key: str, dry_run: bool = False) -> dict:
    """Migrate a single state to the chatbot platform. Returns migration result."""
    info = STATES[state_key]
    if info.get("skip"):
        print(f"  [SKIP] {state_key}: already on platform")
        return {"state": state_key, "status": "skipped"}

    config = load_state_config(state_key)
    doc_files = get_doc_files(state_key)
    print(f"\n{'='*60}")
    print(f"  Migrating: {info['name']}")
    print(f"  State code: {info['state_code']}")
    print(f"  Documents: {len(doc_files)}")
    for f in doc_files:
        print(f"    - {f.name} ({f.stat().st_size / 1024:.1f} KB)")
    print(f"{'='*60}")

    if dry_run:
        print("  [DRY RUN] Would create org, chatbot, upload docs")
        return {"state": state_key, "status": "dry_run", "docs": len(doc_files)}

    headers = {"X-Platform-Key": PLATFORM_KEY}
    client = httpx.Client(base_url=PLATFORM_URL, timeout=TIMEOUT)

    # Step 1: Check if org already exists
    r = client.get("/api/v1/organizations", headers=headers)
    r.raise_for_status()
    existing_orgs = r.json()["items"]
    org = next((o for o in existing_orgs if o["state_code"] == info["state_code"]), None)

    if org:
        org_id = org["id"]
        print(f"  [EXISTS] Org already exists: {org['slug']} (id={org_id})")
    else:
        # Create org
        r = client.post(
            "/api/v1/organizations",
            headers=headers,
            json={
                "name": info["name"],
                "state_code": info["state_code"],
                "contact_email": info["contact_email"],
                "max_chatbots": 5,
            },
        )
        r.raise_for_status()
        org = r.json()
        org_id = org["id"]
        print(f"  [CREATED] Org: {org['slug']} (id={org_id})")

    # Step 2: Create API key for the org
    time.sleep(1)  # Rate limit backoff
    r = client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        headers=headers,
        json={"label": f"{state_key}-migration-key"},
    )
    r.raise_for_status()
    key_data = r.json()
    api_key = key_data["raw_key"]
    print(f"  [CREATED] API key: {key_data['key_prefix']}...")

    # Step 3: Check if chatbot already exists for this org
    org_headers = {"X-API-Key": api_key}
    time.sleep(1)  # Rate limit backoff
    r = client.get("/api/v1/chatbots", headers=org_headers)
    r.raise_for_status()
    existing_bots = r.json()["items"]
    if existing_bots:
        bot = existing_bots[0]
        print(f"  [EXISTS] Chatbot already exists: {bot['slug']} (id={bot['id']}), skipping creation")
        client.close()
        return {
            "state": state_key, "status": "exists",
            "org_id": org_id, "chatbot_id": bot["id"],
            "chatbot_slug": bot["slug"], "api_key_prefix": key_data["key_prefix"],
            "docs_uploaded": 0,
        }

    chatbot_name = f"{info['state_code']} Health Assistant"
    domain_keywords = config.get("allowed_topics", [])
    time.sleep(1)  # Rate limit backoff

    r = client.post(
        "/api/v1/chatbots",
        headers=org_headers,
        json={
            "name": chatbot_name,
            "system_prompt": config.get("custom_instructions", ""),
            "welcome_message": config.get("greeting_message", "Hello!"),
            "fallback_message": config.get("refusal_message", "I don't have that information."),
            "temperature": 0.1,
            "top_k": 7,
            "min_confidence": 0.4,
            "enable_citations": True,
            "enable_grounding": True,
            "strict_domain": True,
            "domain_keywords": domain_keywords,
        },
    )
    r.raise_for_status()
    chatbot = r.json()
    chatbot_id = chatbot["id"]
    chatbot_slug = chatbot["slug"]
    print(f"  [CREATED] Chatbot: {chatbot_slug} (id={chatbot_id})")

    # Step 4: Upload documents
    uploaded = 0
    for doc_path in doc_files:
        mime = MIME_MAP.get(doc_path.suffix.lower(), "application/octet-stream")
        with open(doc_path, "rb") as f:
            r = client.post(
                f"/api/v1/chatbots/{chatbot_id}/documents",
                headers=org_headers,
                files={"file": (doc_path.name, f, mime)},
            )
        if r.status_code == 409:
            print(f"  [SKIP] Doc already uploaded: {doc_path.name}")
        elif r.status_code == 201:
            doc_resp = r.json()
            print(f"  [UPLOADED] {doc_path.name} -> status={doc_resp['status']}")
            uploaded += 1
        else:
            print(f"  [ERROR] {doc_path.name}: {r.status_code} {r.text}")

    # Step 5: Wait for document processing (poll until ready or timeout)
    if uploaded > 0:
        print("  Waiting for document processing...")
        for attempt in range(30):
            time.sleep(2)
            r = client.get(
                f"/api/v1/chatbots/{chatbot_id}/documents",
                headers=org_headers,
            )
            r.raise_for_status()
            docs = r.json()["items"]
            statuses = [d["status"] for d in docs]
            if all(s in ("ready", "failed") for s in statuses):
                ready = sum(1 for s in statuses if s == "ready")
                failed = sum(1 for s in statuses if s == "failed")
                total_chunks = sum(d.get("chunk_count", 0) for d in docs)
                print(f"  [DONE] {ready} ready, {failed} failed, {total_chunks} total chunks")
                break
            print(f"  ... processing ({attempt+1}/30): {statuses}")
        else:
            print("  [WARN] Timeout waiting for processing")

    # Step 6: Activate chatbot
    time.sleep(1)
    r = client.post(
        f"/api/v1/chatbots/{chatbot_id}/activate",
        headers=org_headers,
    )
    if r.status_code == 200:
        print(f"  [ACTIVATED] Chatbot is now live at: POST /api/v1/chat/{chatbot_slug}")
    else:
        print(f"  [WARN] Activate returned {r.status_code}: {r.text}")

    # Step 7: Quick smoke test
    print("  Running smoke test...")
    r = client.post(
        f"/api/v1/chat/{chatbot_slug}",
        json={
            "message": "What is the enrollment process?",
            "conversation_id": None,
            "external_user_id": "migration-test",
            "channel": "migration",
        },
    )
    if r.status_code == 200:
        resp = r.json()
        answer = resp.get("answer", "")[:150]
        confidence = resp.get("confidence_level", "?")
        print(f"  [SMOKE TEST PASSED] confidence={confidence}, answer={answer}...")
    else:
        print(f"  [SMOKE TEST] Status {r.status_code}: {r.text[:200]}")

    client.close()

    result = {
        "state": state_key,
        "status": "migrated",
        "org_id": org_id,
        "chatbot_id": chatbot_id,
        "chatbot_slug": chatbot_slug,
        "api_key_prefix": key_data["key_prefix"],
        "docs_uploaded": uploaded,
    }
    print(f"\n  Result: {json.dumps(result, indent=2)}")
    return result


def main():
    parser = argparse.ArgumentParser(description="Migrate state RAG chatbots to platform")
    parser.add_argument("--state", type=str, help="State to migrate (e.g. zamfara)")
    parser.add_argument("--all", action="store_true", help="Migrate all states")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done")
    args = parser.parse_args()

    if not args.state and not args.all:
        parser.print_help()
        sys.exit(1)

    states_to_migrate = list(STATES.keys()) if args.all else [args.state]
    results = []

    for state in states_to_migrate:
        if state not in STATES:
            print(f"Unknown state: {state}")
            continue
        try:
            result = migrate_state(state, dry_run=args.dry_run)
            results.append(result)
        except Exception as e:
            print(f"  [ERROR] Migration failed for {state}: {e}")
            results.append({"state": state, "status": "error", "error": str(e)})

    # Save results
    output_path = AI_DIR / "scripts" / "migration_results.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nResults saved to: {output_path}")


if __name__ == "__main__":
    main()
