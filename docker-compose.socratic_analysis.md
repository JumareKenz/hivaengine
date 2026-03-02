# Task 2: Docker Compose Development Environment - Socratic Analysis

## Starting Question

**"What is the fundamental requirement of a development environment for a distributed health AI system, and what assumptions about 'production parity' are we inheriting that may not serve developer productivity?"**

---

## Socratic Dialogue

### Q1: What is the ESSENTIAL purpose of a development environment? (Strip away all assumptions)

**A:** A development environment exists for ONE purpose: **Enable rapid, safe iteration on code.**

Everything else is secondary. The irreducible minimum is:
1. Code changes reflected immediately (feedback loop)
2. All services start together (integration testing)
3. Isolation from production (safety)

**Inherited Complexity Identified:**
- Kubernetes complexity for local dev (overkill)
- Exact production replica (slows iteration)
- Manual service startup (error-prone)
- Shared databases between dev/prod (dangerous)

**What We Actually Need:** One command to start everything, hot reload, isolated data.

---

### Q2: Why do we currently struggle with environment setup?

**Current State Analysis:**
1. Each service has different startup procedures
2. Database dependencies need manual configuration
3. No standard way to run all services together
4. Configuration scattered across services

**Q: Is there a fundamental reason for this complexity?**

**A: No.** Each service was developed independently, leading to:
- Different dependency versions
- Different configuration patterns
- Different startup scripts
- No shared infrastructure

**The Fundamental Truth:** All services need the same things: compute, storage, networking. The differences are incidental, not essential.

---

### Q3: What are the IRREVOCABLE constraints?

**Physical Constraints:**
1. **Port binding**: Only one service per port on a host
2. **Resource limits**: Local machines have finite CPU/memory
3. **Network isolation**: Services must not conflict
4. **Persistence**: Data must survive container restarts

**Business Constraints:**
1. **HIPAA compliance**: PHI must not leak between environments
2. **State isolation**: Osun data must not appear in Zamfara queries
3. **Developer laptops**: Must run on 8GB RAM, 4 CPU cores

**Technical Constraints:**
1. **Hot reload**: Python code changes must reflect immediately
2. **Health checks**: Services must wait for dependencies
3. **Log aggregation**: Logs must be viewable in one place

---

### Q4: What complexity is INHERITED vs NECESSARY?

| Component | Inherited | Necessary | Rationale |
|-----------|-----------|-----------|-----------|
| Kubernetes (k8s) for local dev | ✅ Inherited | ❌ Docker Compose | k8s is for orchestration, not dev |
| Separate DB per service | ✅ Inherited | ❌ Schema isolation | PostgreSQL handles schemas well |
| Manual service startup | ✅ Inherited | ❌ Compose dependency order | Health checks handle this |
| Production data in dev | ✅ Inherited | ❌ Synthetic data only | Never use real PHI in dev |
| NGINX for routing | ❌ Necessary | ✅ Yes | Single entry point |
| Redis for caching | ❌ Necessary | ✅ Yes | Shared caching layer |
| Health checks | ❌ Necessary | ✅ Yes | Dependency management |

---

### Q5: What would make this FAIL catastrophically?

**Failure Modes:**

1. **Database corruption**
   - Developer runs migration on wrong database
   - Mitigation: Clear environment naming, read-only replicas for analytics

2. **Port conflicts**
   - Another service using port 5432 (PostgreSQL)
   - Mitigation: Document ports, allow configuration

3. **Resource exhaustion**
   - All 9 services + databases exceed laptop RAM
   - Mitigation: Resource limits in compose, selective service startup

4. **Data persistence loss**
   - `docker-compose down -v` deletes all data
   - Mitigation: Named volumes, backup documentation

5. **Network conflicts**
   - Corporate VPN conflicts with Docker network
   - Mitigation: Configurable subnet, host networking fallback

6. **Hot reload not working**
   - Code changes don't reflect, developer confusion
   - Mitigation: Volume mounts with :ro, clear reload logs

---

### Q6: How can this be REDUCED to its minimal form?

**Minimal Docker Compose:**
```yaml
version: "3.8"
services:
  postgres:      # One DB, multiple schemas
  mysql:         # Analytics (read-only)
  redis:         # Shared cache
  service-1:     # Hot reload enabled
  service-2:
  nginx:         # Routes to all services
```

**What We Remove:**
- ❌ Kubernetes complexity
- ❌ Separate databases per service
- ❌ Manual dependency management
- ❌ Production data
- ❌ Certificate management (use HTTP for dev)

---

### Q7: What are we ASSUMING that might not be true?

| Assumption | Challenge | Validation |
|------------|-----------|------------|
| All developers have Docker Desktop | Some use Linux natively | Support both |
| 8GB RAM is sufficient | With 9 services might be tight | Resource limits |
| Hot reload works for all services | Some may need special handling | Test each service |
| Schema isolation is sufficient | Blast radius if one service hogs connections | Connection pooling |
| Network 172.20.0.0/16 is free | May conflict with corporate VPN | Make configurable |
| One PostgreSQL instance is enough | Different versions needed? | Check compatibility |

---

### Q8: What does "production parity" actually mean?

**The Myth:** Dev must match production exactly.

**The Reality:** Dev needs to match production **behavior**, not **infrastructure**.

| Aspect | Dev Approach | Production Approach |
|--------|--------------|---------------------|
| Database | Single PostgreSQL, multiple schemas | Could be separate instances |
| TLS | HTTP only | HTTPS with certificates |
| Scaling | Single replica | Multiple replicas |
| Secrets | .env file | Docker Secrets / Vault |
| Logging | stdout + Loki | Structured to central system |

**Implication:** Optimize dev for speed, production for reliability.

---

## Summary: Fundamental Truths Identified

1. **Dev environment = rapid iteration** (not production replica)
2. **One command startup** (`docker-compose up -d`)
3. **Schema isolation > separate databases** (simpler operations)
4. **Hot reload essential** (fast feedback)
5. **Synthetic data only** (never PHI in dev)

## Design Decisions from First Principles

| Decision | Rationale |
|----------|-----------|
| Single PostgreSQL | Schema isolation sufficient, reduces complexity |
| Named volumes | Data persistence across restarts |
| Health check dependencies | Services start in correct order |
| Hot reload volumes | Code changes reflect immediately |
| Resource limits | Prevents laptop exhaustion |
| NGINX gateway | Single entry point, routes to services |
| Read-only MySQL | Prevents accidental analytics writes |
