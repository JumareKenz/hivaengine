# Task 2: Docker Compose - First Principles Breakdown

## Fundamental Truths

### 1. A Developer Should Start Working in Under 5 Minutes

**Truth:** Every minute spent on setup is a minute not spent on features.

**Implication:**
```bash
# Target experience:
git clone <repo>
cd hiva
cp .env.template .env  # Fill in API keys
docker-compose up -d   # Everything starts
# Developer opens IDE and starts coding
```

**What We Remove:**
- ❌ Manual database setup
- ❌ Individual service startup
- ❌ Dependency installation
- ❌ Configuration file editing

---

### 2. Code Changes Must Reflect Immediately

**Truth:** Developers think in edit-save-test cycles, not build-deploy cycles.

**Implementation:**
```yaml
services:
  admin_chat:
    volumes:
      - ./services/ai/admin_chat/app:/app/app:ro
    command: uvicorn main:app --reload
```

**Why read-only (:ro)?**
- Prevents container from modifying host files
- Security: Container compromise can't write to host
- Clarity: Source of truth is host filesystem

---

### 3. Services Must Wait for Dependencies

**Truth:** A service that starts before its database will crash.

**Implementation:**
```yaml
depends_on:
  postgres:
    condition: service_healthy

healthcheck:
  test: ["CMD-SHELL", "pg_isready -U hiva"]
  interval: 5s
  retries: 5
```

**Order guarantees:**
1. Infrastructure first (postgres, mysql, redis, qdrant)
2. AI services next (clinical_pph, claims, admin_chat, chatbot)
3. Gateway last (nginx)

---

### 4. Data Must Survive Container Restarts

**Truth:** Developers restart containers frequently. Losing data each time is unacceptable.

**Implementation:**
```yaml
volumes:
  postgres_data:
    driver: local
```

Not:
```yaml
# Don't do this - data lost on down
volumes:
  - /tmp/postgres:/var/lib/postgresql/data
```

**Cleanup safety:**
```bash
docker-compose down        # Keeps volumes (safe)
docker-compose down -v     # Deletes volumes (dangerous - requires explicit flag)
```

---

### 5. Development Data Must Be Synthetic

**Truth:** Real PHI in development violates HIPAA and Nigerian data protection laws.

**Implementation:**
- Init scripts create realistic but fake data
- Names are generated, not real patients
- IDs follow same patterns but don't map to real people
- State codes match production structure

**Verification:**
```sql
-- All enrollees should have obviously fake names
SELECT full_name FROM enrollees 
WHERE full_name NOT LIKE '%Test%' 
  AND full_name NOT LIKE '%Demo%';
-- Should return 0 rows in dev
```

---

## Minimal Working System

### The Simplest Possible Compose File

```yaml
version: "3.8"
services:
  postgres:
    image: postgres:15-alpine
    environment:
      POSTGRES_PASSWORD: dev
    volumes:
      - pg_data:/var/lib/postgresql/data
    ports:
      - "5432:5432"

  app:
    build: .
    ports:
      - "8000:8000"
    volumes:
      - ./app:/app:ro
    depends_on:
      - postgres

volumes:
  pg_data:
```

This is the irreducible minimum. Everything else adds convenience.

---

## Service Design

### Clinical PPH Service

```yaml
clinical_pph:
  build:
    context: ./services/ai
    dockerfile: clinical_pph/Dockerfile
  environment:
    QDRANT_HOST: qdrant
    REDIS_URL: redis://redis:6379/0
  volumes:
    - ./services/ai/clinical_pph:/app/clinical_pph:ro
    - ./services/ai/shared:/app/shared:ro
  ports:
    - "8002:8002"
  depends_on:
    qdrant:
      condition: service_healthy
```

**Key decisions:**
- **Port 8002**: Avoids conflict with other services (8000, 8001, 8003)
- **Shared volume**: Changes to shared auth reflect immediately
- **Health check dependency**: Waits for Qdrant to be ready

---

### Claims Automation Service

```yaml
claims_automation:
  build:
    context: ./services/ai/claims_automation
  environment:
    DATABASE_URL: postgresql://hiva:hiva_dev_password@postgres:5432/hiva_shared?options=-csearch_path=dcal_claims,public
  depends_on:
    postgres:
      condition: service_healthy
```

**Key decisions:**
- **Schema specification**: Uses `dcal_claims` schema explicitly
- **Connection string**: Full URL with credentials for simplicity
- **Read-write access**: Claims service needs to write

---

### Admin Chat Service

```yaml
admin_chat:
  build:
    context: ./services/ai/admin_chat
  environment:
    ANALYTICS_DB_HOST: mysql
    ANALYTICS_DB_USER: hiva_readonly  # Read-only user
  depends_on:
    mysql:
      condition: service_healthy
```

**Key decisions:**
- **Read-only user**: Prevents accidental modifications
- **MySQL for analytics**: Separate from PostgreSQL operational data

---

### Chatbot Platform Service

```yaml
chatbot_platform:
  build:
    context: ./services/ai/chatbot_platform
  environment:
    DATABASE_URL: postgresql+asyncpg://hiva@postgres:5432/hiva_shared?options=-csearch_path=chatbot_platform,public
  depends_on:
    postgres:
      condition: service_healthy
    redis:
      condition: service_healthy
    qdrant:
      condition: service_healthy
```

**Key decisions:**
- **Async PostgreSQL**: Uses `postgresql+asyncpg` driver
- **Most dependencies**: Needs DB, cache, and vector store

---

## Database Consolidation

### Single PostgreSQL, Multiple Schemas

```sql
-- dcal_claims schema
CREATE SCHEMA dcal_claims;
CREATE TABLE dcal_claims.claims (...);

-- chatbot_platform schema  
CREATE SCHEMA chatbot_platform;
CREATE TABLE chatbot_platform.organizations (...);

-- shared_cache schema
CREATE SCHEMA shared_cache;
CREATE TABLE shared_cache.query_cache (...);
```

**Benefits:**
- One container to manage
- Shared connection pool
- Cross-schema queries possible (with permissions)
- Single backup/restore

**Trade-offs:**
- Blast radius if PostgreSQL fails
- Schema-specific tuning harder
- Version upgrades affect all services

**Mitigation:**
- Health checks catch issues early
- Resource limits prevent one service from starving others
- Separate production instances if needed

---

## Network Design

### Isolated Bridge Network

```yaml
networks:
  hiva_network:
    driver: bridge
    ipam:
      config:
        - subnet: 172.20.0.0/16
```

**Benefits:**
- Services can reach each other by name (DNS)
- Isolated from host network
- Predictable IP range

**Service discovery:**
```python
# Inside container
DATABASE_URL = "postgresql://hiva@postgres:5432/hiva_shared"
# 'postgres' resolves to the postgres container IP
```

---

## Health Checks

### Dependency Management

```yaml
healthcheck:
  test: ["CMD-SHELL", "pg_isready -U hiva -d hiva_shared"]
  interval: 5s
  timeout: 5s
  retries: 5
  start_period: 10s
```

**Timing decisions:**
- **Interval: 5s**: Quick detection without spamming
- **Timeout: 5s**: Database should respond quickly
- **Retries: 5**: 25 seconds total before marking unhealthy
- **Start period: 10s**: Allow time for initialization

---

## Resource Limits

### Preventing Laptop Exhaustion

```yaml
services:
  clinical_pph:
    deploy:
      resources:
        limits:
          cpus: '0.5'
          memory: 512M
        reservations:
          cpus: '0.25'
          memory: 256M
```

**Why limits matter:**
- Clinical PPH uses ML models that can consume unlimited RAM
- Without limits, one service can crash the whole system
- Reservations ensure minimum guaranteed resources

---

## Failure Modes

| Scenario | Detection | Recovery |
|----------|-----------|----------|
| Port conflict | Startup failure | Change port in .env |
| Out of memory | Container killed | Increase limit or reduce services |
| Database corruption | Health check fails | `docker-compose down -v` and restart |
| Volume permission error | Permission denied | `sudo chown -R $USER:$USER .` |
| Network conflict | Can't reach services | Change subnet in compose file |
| Hot reload not working | Code changes ignored | Check volume mount paths |

---

## Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| First startup time | < 5 minutes | `time docker-compose up -d` |
| Hot reload latency | < 2 seconds | Stopwatch code change to visible |
| Memory usage | < 6GB total | `docker stats` |
| Services healthy | 100% | `docker-compose ps` |
| Clean shutdown | < 30 seconds | `time docker-compose down` |
