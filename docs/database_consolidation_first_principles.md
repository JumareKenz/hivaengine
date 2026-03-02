# Task 3: Database Consolidation - First Principles Breakdown

## Fundamental Truths

### 1. PostgreSQL Schema = Namespace, Not Database

**Truth:** PostgreSQL schemas are lightweight namespaces. They provide the same logical separation as separate databases with less overhead.

**Implication:**
```sql
-- Service 1 connects to schema dcal_claims
SET search_path TO dcal_claims, public;
SELECT * FROM claims;  -- Uses dcal_claims.claims

-- Service 2 connects to schema chatbot_platform
SET search_path TO chatbot_platform, public;
SELECT * FROM organizations;  -- Uses chatbot_platform.organizations
```

**What changes:**
- Connection string adds `?options=-csearch_path=schema_name,public`
- Table references remain the same within each service
- Cross-schema queries possible when needed: `SELECT * FROM dcal_claims.claims`

---

### 2. Connection Pooling Is Required Regardless

**Truth:** Whether databases are separate or shared, services need connection pooling.

**Without pooling:**
- Each request opens/closes connection (expensive)
- Risk of connection exhaustion
- No connection reuse

**With PgBouncer:**
```
Service A ──┐
Service B ──┼──► PgBouncer ──► PostgreSQL
Service C ──┘     (pool)        (100 max)
                 (20 per svc)
```

**Configuration:**
```ini
[databases]
hiva_shared = host=localhost port=5432 dbname=hiva_shared

[pgbouncer]
pool_mode = transaction
max_client_conn = 1000
default_pool_size = 20
reserve_pool_size = 5
```

---

### 3. Backup Granularity Achievable at Schema Level

**Truth:** `pg_dump` supports schema-level exports.

```bash
# Backup specific schema
pg_dump -n dcal_claims hiva_shared > dcal_claims_backup.sql

# Restore specific schema
psql hiva_shared < dcal_claims_backup.sql

# Backup all schemas separately
pg_dump -n dcal_claims hiva_shared > dcal_claims.sql
pg_dump -n chatbot_platform hiva_shared > chatbot_platform.sql
pg_dump -n shared_cache hiva_shared > shared_cache.sql
```

**Granular restore:**
```bash
# Restore just one service's data without affecting others
psql hiva_shared -c "DROP SCHEMA dcal_claims CASCADE;"
psql hiva_shared < dcal_claims_backup.sql
```

---

### 4. Migration Is Reversible

**Truth:** Until we delete the old database, we can roll back.

**Blue-Green Migration Process:**

```
Phase 1: Setup
┌─────────────┐    ┌──────────────────────────┐
│ Old DCAL DB │    │  New Shared PostgreSQL   │
│  (running)  │    │  dcal_claims schema      │
└──────┬──────┘    │  (empty, ready)          │
       │           └──────────────────────────┘
       │                    ▲
       │                    │ (sync not started)
       └────────────────────┘

Phase 2: Sync
┌─────────────┐    ┌──────────────────────────┐
│ Old DCAL DB │───►│  New Shared PostgreSQL   │
│  (running)  │    │  dcal_claims schema      │
└──────┬──────┘    │  (data migrating)        │
       │           └──────────────────────────┘
       │                    ▲
       │                    │ (dual-write setup)
       └────────────────────┘

Phase 3: Cutover
┌─────────────┐    ┌──────────────────────────┐
│ Old DCAL DB │    │  New Shared PostgreSQL   │
│ (read-only) │    │  dcal_claims schema      │
└─────────────┘    │  (active, dual-write)    │
                   └──────────────────────────┘
                            │
                            ▼
                      DCAL Service
                      (new connection string)

Phase 4: Retirement
                      ┌──────────────────────────┐
                      │  New Shared PostgreSQL   │
                      │  dcal_claims schema      │
                      │  (sole source of truth)  │
                      └──────────────────────────┘
                               │
                               ▼
                         DCAL Service
```

---

## Minimal Working System

### The Simplest Possible Consolidation

```sql
-- 1. Create schemas
CREATE SCHEMA dcal_claims;
CREATE SCHEMA chatbot_platform;

-- 2. Create tables in respective schemas
CREATE TABLE dcal_claims.claims (
    id SERIAL PRIMARY KEY,
    claim_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    -- ... other columns
);

CREATE TABLE chatbot_platform.organizations (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    -- ... other columns
);

-- 3. Create users with schema-specific access
CREATE USER dcal_service WITH PASSWORD 'secure_password';
GRANT USAGE ON SCHEMA dcal_claims TO dcal_service;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA dcal_claims TO dcal_service;

CREATE USER chatbot_service WITH PASSWORD 'secure_password';
GRANT USAGE ON SCHEMA chatbot_platform TO chatbot_service;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA chatbot_platform TO chatbot_service;

-- 4. Connection strings (unchanged table references)
-- DCAL: postgresql://dcal_service@localhost/hiva_shared?options=-csearch_path=dcal_claims,public
-- Chatbot: postgresql://chatbot_service@localhost/hiva_shared?options=-csearch_path=chatbot_platform,public
```

---

## Connection String Migration

### Before (Separate Databases)

```python
# DCAL
DATABASE_URL = "postgresql://user:pass@dcal-db:5432/dcal_production"

# Chatbot Platform
DATABASE_URL = "postgresql://user:pass@chatbot-db:5432/chatbot_production"
```

### After (Shared Database, Schema Isolation)

```python
# DCAL
DATABASE_URL = "postgresql://user:pass@shared-db:5432/hiva_shared?options=-csearch_path=dcal_claims,public"

# Chatbot Platform
DATABASE_URL = "postgresql://user:pass@shared-db:5432/hiva_shared?options=-csearch_path=chatbot_platform,public"
```

**Code changes required:** None (if using ORM with search_path set)

---

## PgBouncer Configuration

### Per-Schema Connection Limits

```ini
; pgbouncer.ini
[databases]
hiva_dcal = host=localhost port=5432 dbname=hiva_shared
hiva_chatbot = host=localhost port=5432 dbname=hiva_shared

[pgbouncer]
listen_port = 6432
listen_addr = *
auth_type = md5
auth_file = /etc/pgbouncer/userlist.txt

; Pool settings
pool_mode = transaction
max_client_conn = 1000
default_pool_size = 20
reserve_pool_size = 5
reserve_pool_timeout = 3

; Timeouts
server_idle_timeout = 600
server_lifetime = 3600
client_idle_timeout = 60
client_login_timeout = 60

; Logging
log_connections = 1
log_disconnections = 1
stats_period = 60
```

**Service connection strings with PgBouncer:**
```python
# Via PgBouncer (port 6432)
DATABASE_URL = "postgresql://user:pass@pgbouncer:6432/hiva_dcal?options=-csearch_path=dcal_claims,public"
```

---

## Performance Considerations

### Shared Buffer Cache

**Benefit of shared database:** All schemas share the buffer cache.

```
Query: SELECT * FROM dcal_claims.claims WHERE id = 123
        │
        ▼
┌─────────────────────────────────────┐
│  PostgreSQL Shared Buffer Cache     │
│  ┌──────────────┐ ┌──────────────┐  │
│  │ dcal_claims  │ │chatbot_platform│ │
│  │   blocks     │ │    blocks     │ │
│  └──────────────┘ └──────────────┘  │
└─────────────────────────────────────┘
        │
        ▼
    Disk I/O (if not in cache)
```

**Hot data from both schemas stays in memory.**

### Query Performance

| Metric | Separate DBs | Shared DB |
|--------|-------------|-----------|
| Buffer cache | Split between instances | Shared, more effective |
| Query planning | Independent | Shared statistics |
| Lock contention | Lower | Slightly higher (mitigated by schemas) |
| Connection overhead | Higher (2x connections) | Lower (pooled) |

---

## Migration Steps

### Phase 1: Preparation

1. **Audit current schemas**
   ```sql
   -- In DCAL database
   \dt  -- List all tables
   \dp  -- List privileges
   
   -- In Chatbot database
   \dt
   \dp
   ```

2. **Check for naming conflicts**
   ```bash
   # Both services might have 'users' table
   # Solution: Keep separate or rename to 'dcal_users', 'chatbot_users'
   ```

3. **Set up new PostgreSQL instance** (or use existing one)

4. **Create schemas and users**

### Phase 2: Data Migration

1. **Export from old databases**
   ```bash
   pg_dump -h dcal-db -U user dcal_production > dcal_export.sql
   pg_dump -h chatbot-db -U user chatbot_production > chatbot_export.sql
   ```

2. **Modify exports to use schemas**
   ```bash
   # Add schema qualification to CREATE TABLE statements
   sed -i 's/CREATE TABLE /CREATE TABLE dcal_claims./g' dcal_export.sql
   sed -i 's/CREATE TABLE /CREATE TABLE chatbot_platform./g' chatbot_export.sql
   ```

3. **Import to shared database**
   ```bash
   psql -h shared-db -U admin hiva_shared < dcal_export.sql
   psql -h shared-db -U admin hiva_shared < chatbot_export.sql
   ```

### Phase 3: Dual-Write (Optional)

1. **Configure services to write to both**
   - Old database (primary)
   - New database (secondary, for validation)

2. **Run for 24-48 hours**
   - Compare data consistency
   - Monitor performance

### Phase 4: Cutover

1. **Switch connection strings** in services
2. **Verify connectivity**
3. **Monitor error rates**
4. **Keep old database read-only for 1 week**

### Phase 5: Retirement

1. **Verify no issues for 1 week**
2. **Archive old database** (final backup)
3. **Decommission old infrastructure**

---

## Failure Modes & Mitigation

| Failure | Detection | Mitigation |
|---------|-----------|------------|
| Schema conflict | Pre-migration audit | Rename tables if needed |
| Data loss | Validation scripts | Keep backups, test restores |
| Connection limits | Monitoring alerts | PgBouncer tuning |
| Query performance | Slow query log | Index optimization |
| Migration rollback | Health checks | Keep old DB running |

---

## Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| Migration downtime | < 5 minutes | Time from switch to first successful query |
| Query performance | < 110% of baseline | p95 query latency vs separate DBs |
| Data integrity | 100% | Row count match, checksum validation |
| Connection availability | 99.9% | Failed connection rate |
| Storage efficiency | < 150% of separate | Total storage used vs sum of separate |
