# Customer VPC / On-Premise Deployment Guide

Sidecar + PrivateLink architecture for agencies and states running HIVA Admin
Analytics inside their own network perimeter.

---

## Architecture Overview

```mermaid
graph TD
    subgraph Customer VPC / On-Prem
        EHR[(EHR / HIS Database)]
        SIDECAR[HIVA Sidecar Container]
        VAULT_LOCAL[Vault Agent / HKDF Key]
    end

    subgraph HIVA Platform (cloud)
        PLATFORM_DB[(Platform Metadata DB)]
        ADMIN_API[Admin Chat API :8001]
        REDIS[(Redis Rate-Limit Cache)]
    end

    subgraph Operator
        BROWSER[Admin Browser]
    end

    BROWSER -- HTTPS / JWT --> ADMIN_API
    ADMIN_API -- TLS PrivateLink --> SIDECAR
    SIDECAR -- TCP (internal) --> EHR
    SIDECAR -- TLS PrivateLink --> PLATFORM_DB
    VAULT_LOCAL -- wraps/unwraps DEK --> SIDECAR
```

**Key principles:**
- The EHR/HIS database **never** leaves the customer network.
- The sidecar acts as a **read-only query proxy**: it receives sanitised SQL from
  the HIVA platform, executes it, and returns rows — no plaintext credentials
  are transmitted over the wire.
- All credentials are AES-256-GCM encrypted at rest (see *Credential Encryption*
  below) and never logged.

---

## Required Environment Variables

Set these in `.env` or via a secrets manager before starting any container.

### Platform Metadata DB
```bash
# PostgreSQL DSN for the platform metadata DB.
# Stores encrypted connection records, schema cache, and audit log.
PLATFORM_DB_URL=postgresql://hiva_app:PASSWORD@platform-db.internal:5432/hiva_platform

# Auto-apply CREATE TABLE IF NOT EXISTS at startup (disable in prod; use Alembic).
PLATFORM_DB_AUTO_MIGRATE=false
```

### Credential Encryption (choose ONE)
```bash
# Option A – Local HKDF key (no Vault required):
# Generate: python -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"
MASTER_ENCRYPTION_KEY=<32-byte base64>

# Option B – HashiCorp Vault transit (recommended for enterprise):
VAULT_ENABLED=true
VAULT_URL=http://vault.internal:8200
VAULT_ROLE_ID=<approle_role_id>
VAULT_SECRET_ID=<approle_secret_id>
VAULT_TRANSIT_MOUNT=transit
```

### Rate Limiting
```bash
REDIS_URL=redis://redis.internal:6379/0
ORG_CHAT_RATE_LIMIT_PER_HOUR=60       # default (org-level overrides via DB)
ORG_INSIGHT_RATE_LIMIT_PER_HOUR=20
ENTERPRISE_CHAT_RATE_LIMIT=500
ENTERPRISE_INSIGHT_RATE_LIMIT=200
```

### Org DB Connection Pool
```bash
MAX_POOLS_PER_ORG=3
POOL_IDLE_TIMEOUT_SECONDS=300
ORG_QUERY_MAX_ROWS=1000
SCHEMA_CACHE_TTL_SECONDS=14400
```

### Health Monitor
```bash
# How often the background health checker runs (seconds; 4–6 hours = 14400–21600)
CONNECTION_HEALTH_CHECK_INTERVAL=14400
# Number of consecutive failures before alerting and marking status='error'
CONNECTION_HEALTH_FAILURE_THRESHOLD=3
```

---

## Deploying the Platform Metadata DB Inside Customer VPC

The platform metadata DB holds no PHI — only encrypted credentials, schema
snapshots, and NL-query audit entries.

### Minimal PostgreSQL setup
```sql
-- Create dedicated DB and role
CREATE DATABASE hiva_platform;
CREATE ROLE hiva_app WITH LOGIN PASSWORD 'CHANGE_ME';
GRANT CONNECT ON DATABASE hiva_platform TO hiva_app;

-- After Alembic migration (see below):
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO hiva_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO hiva_app;

-- Audit log hardening: prevent app from modifying historical rows
REVOKE UPDATE, DELETE ON query_audit_log FROM hiva_app;
```

### Running Alembic migrations
```bash
cd /opt/hiva/services/ai/admin_chat
PLATFORM_DB_URL=postgresql://hiva_app:CHANGE_ME@localhost:5432/hiva_platform \
  alembic upgrade head
```

---

## HashiCorp Vault Setup (Option B)

### 1. Enable transit secrets engine
```bash
vault secrets enable -path=transit transit
vault write transit/keys/hiva-org-template type=aes256-gcm96
```

### 2. Create AppRole for the service
```hcl
# policy: hiva-transit-policy.hcl
path "transit/encrypt/hiva-org-*" { capabilities = ["create", "update"] }
path "transit/decrypt/hiva-org-*" { capabilities = ["create", "update"] }
path "transit/keys/hiva-org-*"    { capabilities = ["create", "update", "read"] }
```
```bash
vault policy write hiva-transit hiva-transit-policy.hcl
vault auth enable approle
vault write auth/approle/role/hiva-admin \
  policies=hiva-transit \
  token_ttl=1h \
  token_max_ttl=4h \
  secret_id_ttl=0
vault read auth/approle/role/hiva-admin/role-id   # → VAULT_ROLE_ID
vault write -f auth/approle/role/hiva-admin/secret-id  # → VAULT_SECRET_ID
```

---

## PrivateLink / VPN Setup

### AWS PrivateLink (recommended)
```
Customer VPC                        HIVA Platform VPC
────────────────                    ─────────────────
EHR DB                              Admin Chat API
   │                                    │
   └──(security group: 3306/5432)──     │
                                        │
NLB Endpoint Service ──PrivateLink──▶  Interface Endpoint
```

1. Create an NLB in the customer VPC targeting the EHR DB port.
2. Create a VPC Endpoint Service from the NLB.
3. In the HIVA Platform VPC, create a VPC Interface Endpoint pointing at it.
4. Set `ANALYTICS_DB_HOST` to the Endpoint DNS name.
5. Allow traffic on port 3306 (MySQL) or 5432 (PostgreSQL) between security groups.

### Self-managed VPN (WireGuard example)
```bash
# Customer side
wg set wg0 peer <HIVA_PLATFORM_PUBLIC_KEY> \
  allowed-ips 10.200.0.0/24 \
  endpoint hiva-platform.example.com:51820

# HIVA Platform side: route 10.10.0.0/16 (customer CIDR) via wg0
ip route add 10.10.0.0/16 dev wg0
```
Set `ANALYTICS_DB_HOST=10.10.0.5` (customer internal IP reachable via VPN tunnel).

---

## Docker-Compose Sidecar Example

```yaml
# docker-compose.sidecar.yml
version: "3.9"

services:
  hiva-admin-chat:
    image: ghcr.io/hiva/admin-chat:latest
    restart: unless-stopped
    ports:
      - "8001:8001"
    environment:
      - PLATFORM_DB_URL=${PLATFORM_DB_URL}
      - MASTER_ENCRYPTION_KEY=${MASTER_ENCRYPTION_KEY}
      - ANALYTICS_DB_HOST=${ANALYTICS_DB_HOST}
      - ANALYTICS_DB_PORT=${ANALYTICS_DB_PORT}
      - ANALYTICS_DB_NAME=${ANALYTICS_DB_NAME}
      - ANALYTICS_DB_USER=${ANALYTICS_DB_USER}
      - ANALYTICS_DB_PASSWORD=${ANALYTICS_DB_PASSWORD}
      - REDIS_URL=redis://redis:6379/0
      - GROQ_API_KEY=${GROQ_API_KEY}
      - JWT_SECRET_KEY=${JWT_SECRET_KEY}
      - ADMIN_API_KEY=${ADMIN_API_KEY}
      - TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN}
      - TELEGRAM_ENABLED=true
      - PLATFORM_DB_AUTO_MIGRATE=false
    volumes:
      - ./config:/app/config:ro
    networks:
      - hiva-internal
    depends_on:
      redis:
        condition: service_healthy

  redis:
    image: redis:7-alpine
    restart: unless-stopped
    command: redis-server --maxmemory 256mb --maxmemory-policy allkeys-lru
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 10s
      timeout: 5s
      retries: 3
    networks:
      - hiva-internal

networks:
  hiva-internal:
    driver: bridge
```

Start with:
```bash
cp .env.template .env && nano .env   # fill in secrets
docker-compose -f docker-compose.sidecar.yml up -d
```

---

## Running the Legacy State Migration

After deploying and running Alembic migrations, bootstrap legacy state
connections (so existing HIP MySQL queries continue to work):

```bash
cd /opt/hiva/services/ai/admin_chat

# Dry run first:
python3 scripts/migrate_legacy_states_to_connections.py --dry-run

# Apply:
python3 scripts/migrate_legacy_states_to_connections.py
```

This creates one `is_hidden=TRUE` connection row per state, all pointing at the
shared HIP MySQL. Hidden connections do not appear in the user-facing API but
are used by the legacy NL-to-SQL pipeline and monitored by the health checker.

---

## Compliance Notes (NDPR / NITDA / 7-Year Audit Retention)

| Requirement | Implementation |
|-------------|---------------|
| **NDPR Art. 2.1** – Lawful basis for processing | Org admin provides explicit DB credentials; consent recorded in audit log |
| **NDPR Art. 2.6** – Data minimisation | Queries are SELECT-only (enforced by 3-layer read-only + sanitizer); LIMIT ≤ 1 000 rows |
| **NITDA CIIP** – Encryption at rest | AES-256-GCM per-field encryption; DEK wrapped with HKDF-SHA256 or Vault transit |
| **NITDA CIIP** – Encryption in transit | TLS 1.2+ for all DB connections; `ssl_mode=require` default |
| **7-year audit retention** | `query_audit_log` is append-only with SHA-256 hash chaining; `REVOKE UPDATE, DELETE` recommended |
| **Breach notification (72h)** | Telegram alerts fire on 3 consecutive health failures; escalation chain configurable |
| **Right to erasure** | PHI stored only in customer DB (not in platform DB); deleting org connection removes all cached schemas and audit metadata |

### Recommended production hardening
```sql
-- Prevent log tampering:
REVOKE UPDATE, DELETE ON query_audit_log FROM hiva_app;

-- Periodic export for long-term retention (cron):
-- pg_dump -t query_audit_log hiva_platform | gzip > /backup/audit_$(date +%F).sql.gz

-- Enable pgaudit for DDL tracing:
-- shared_preload_libraries = 'pgaudit'
-- pgaudit.log = 'ddl, role'
```
