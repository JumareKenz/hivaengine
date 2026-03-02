# Task 1: First Principles Breakdown

## Fundamental Truths

### 1. Authentication is Binary

**Truth:** A request is either authenticated or not. There is no partial authentication.

**Implication:** Our middleware returns either:
- `AuthenticatedUser` object with identity and permissions
- HTTP 401/403 with clear error message

No "maybe" states. No "check again later."

---

### 2. Identity Must Be Verifiable Without State

**Truth:** Distributed systems cannot rely on shared session storage for scalability.

**Implication:** JWT contains all necessary claims:
- `sub`: Who the user is
- `roles`: What they can do  
- `state_code`: Which tenant they belong to
- `exp`: When the token expires

No database lookup required for verification.

---

### 3. Asymmetric Cryptography Enables Trust Distribution

**Truth:** Services can verify tokens without possessing the signing key.

**Implication:** 
- Private key held only by JWT issuer (secure location)
- Public key distributed to all services (can be public)
- Compromised service cannot forge tokens

---

### 4. Expiration is the Only Recovery Mechanism

**Truth:** Once issued, a token cannot be "revoked" without state.

**Implication:**
- Short expiration (1 hour access tokens)
- Refresh tokens for extended sessions (24 hours)
- Emergency key rotation for compromise recovery

---

### 5. Roles Encode Permission, Not Identity

**Truth:** What you can do is more important than who you are for access control.

**Implication:** JWT contains roles, not user attributes:
```json
{
  "roles": ["clinical:read", "claims:process"]
}
```

Not:
```json
{
  "department": "Claims",
  "title": "Manager"
}
```

---

## Minimal Working System

### The Simplest Possible Authentication

```python
# 1. Token issuance (one service)
def issue_token(user_id: str, roles: list) -> str:
    payload = {
        "sub": user_id,
        "roles": roles,
        "exp": now() + 3600
    }
    return jwt.encode(payload, PRIVATE_KEY, algorithm="RS256")

# 2. Token verification (all services)
def verify_token(token: str) -> User:
    payload = jwt.decode(token, PUBLIC_KEY, algorithms=["RS256"])
    return User(
        id=payload["sub"],
        roles=payload["roles"]
    )

# 3. Permission check
@require_role("clinical:read")
def get_clinical_data(user: User):
    ...
```

### What This Removes

| Traditional Approach | First Principles Approach |
|---------------------|---------------------------|
| OAuth2 server | Simple JWT issuer |
| Session database | Stateless tokens |
| Permission database | Claims in JWT |
| Complex middleware | Single `verify_token` function |
| Token revocation service | Short expiration + rotation |

---

## Role Design from First Principles

### Why Roles, Not Permissions?

**Permissions** are granular ("view_claim_12345")
**Roles** are coarse ("clinical:read")

**Truth:** Coarse roles scale better because:
1. JWT size stays bounded
2. Permission changes don't invalidate tokens
3. Humans can reason about roles

### HIVA Role Taxonomy

```
clinical:read          → Access Clinical PPH documents
clinical:search        → Search clinical knowledge base
claims:read            → View claims data
claims:process         → Process/approve claims
claims:admin           → Full claims administration
admin:sql              → Execute SQL queries (admin chat)
admin:config           → Modify system configuration
chatbot:public         → Public chatbot access
chatbot:admin          → Manage chatbot configurations
platform:admin         → Super-admin (all services)
```

### Role Hierarchy (Simplifies Assignment)

```
platform:admin
├── admin:config
├── admin:sql
├── claims:admin
│   ├── claims:process
│   └── claims:read
└── clinical:read
```

---

## Key Management from First Principles

### The Fundamental Problem

**Q:** How do we rotate keys without invalidating all active sessions?

**A:** Dual-key acceptance during rotation window.

### Rotation Strategy

```
Time →

T0:     Key A active (signing + verification)
        Key B exists (verification only)

T0+1h:  Key A stops signing
        Key B starts signing
        Both keys accepted for verification

T0+25h: Key A retired (tokens expired anyway)
        Key B sole active key
```

### Key Storage

| Key Type | Storage | Access |
|----------|---------|--------|
| Private Key | Docker Secret / Vault | Issuer service only |
| Public Key | ConfigMap / File | All services read-only |

---

## Backward Compatibility from First Principles

### The Constraint

Existing API keys must continue working during migration.

### The Solution

**Mapping layer:** Old API keys are mapped to equivalent JWT claims at the gateway.

```
Request with X-API-Key: "cp_old_key_xxx"
           ↓
Gateway looks up key → Maps to JWT claims
           ↓
Generates temporary JWT with those claims
           ↓
Internal services see standard JWT
```

### Migration Timeline

| Phase | Duration | Behavior |
|-------|----------|----------|
| Phase 1 | Days 0-30 | Accept old keys + new JWT |
| Phase 2 | Days 31-60 | Deprecation warnings for old keys |
| Phase 3 | Day 61+ | Old keys rejected |

---

## Failure Modes from First Principles

### What Can Go Wrong?

| Failure | Detection | Recovery |
|---------|-----------|----------|
| Private key leaked | Audit logs show unexpected tokens | Emergency key rotation (5 min) |
| Public key mismatch | All tokens rejected | Sync public key from source |
| Clock skew | Valid tokens rejected | NTP sync + skew tolerance |
| Algorithm attack | Invalid alg header | Explicit RS256 allowlist |
| Token exhaustion | Large role lists | Role compression/limiting |

### Graceful Degradation

**Q:** What if JWT verification fails completely?

**A:** Read-only mode with cached public data only.

```python
if jwt_verification_available:
    return full_response()
else:
    return read_only_cached_response()
```

---

## Implementation Boundaries

### What Belongs in Shared Auth Module

1. **JWT verification** (RS256, claims extraction)
2. **Role checking** (require_role decorator)
3. **Key management** (rotation, caching)
4. **Backward compat** (API key → JWT mapping)

### What Belongs in Individual Services

1. **Permission enforcement** (can user X access resource Y?)
2. **Audit logging** (service-specific context)
3. **Rate limiting** (per-service quotas)

### What Belongs at the Gateway

1. **Token issuance** (centralized, secure)
2. **API key validation** (before JWT conversion)
3. **TLS termination**

---

## Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| Token verification time | < 1ms | Middleware timing |
| Migration completion | 100% API traffic using JWT | Access logs |
| Zero downtime | 0 auth-related outages | Incident tracker |
| Key rotation time | < 5 minutes | Manual test |
| False rejection rate | < 0.1% | Error logs |
