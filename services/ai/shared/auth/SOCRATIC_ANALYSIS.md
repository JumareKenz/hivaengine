# Task 1: Unified Authentication System - Socratic Analysis

## Starting Question

**"What is the most fundamental, irreducible purpose of authentication in a distributed health AI system, and what assumptions about 'security best practices' are we inheriting that may not apply to our specific threat model?"**

---

## Socratic Dialogue

### Q1: What is the ESSENTIAL purpose of authentication? (Strip away all assumptions)

**A:** At its core, authentication answers ONE question: **"Is this entity who they claim to be?"**

Everything else—authorization, audit trails, compliance—is downstream. The irreducible minimum is:
1. Identity verification (prove who you are)
2. Permission enforcement (prove what you can do)

**Inherited Complexity Identified:**
- Session management (not needed with stateless tokens)
- Complex OAuth flows (overkill for service-to-service)
- Certificate-based mTLS (high operational burden)

**What We Actually Need:** A signed assertion of identity that can be verified without a database call.

---

### Q2: Why do we currently have 3 different auth mechanisms?

**Current State Analysis:**
1. **Admin Chat**: Simple API key (`X-API-Key` header, string comparison)
2. **Claims Automation (DCAL)**: JWT with HS256 (shared secret), role-based claims
3. **Chatbot Platform**: Database-backed API keys with SHA256 hashing

**Q: Is there a fundamental reason for these differences?**

**A: No.** Each was chosen for historical reasons:
- Admin Chat: Quick implementation for internal tools
- DCAL: JWT added for role-based access control
- Chatbot Platform: Multi-tenant needs drove database lookup

**The Fundamental Truth:** All three verify identity and permissions. The mechanisms differ only in:
- Where keys are stored (env var vs database)
- How they're validated (string compare vs HMAC vs DB query)
- What claims they carry (none vs roles vs organization ID)

---

### Q3: What are the IRREVOCABLE constraints?

**Physical/Computational Constraints:**
1. **Statelessness**: Services must verify tokens without database calls (scalability)
2. **Asymmetric Verification**: Services should verify without knowing the signing key (security)
3. **Expiration**: Tokens must expire (compromise recovery)
4. **Minimal PII**: Tokens should not contain sensitive health information (privacy)

**Business Constraints (HIVA-specific):**
1. **HIPAA/HISPN compliance**: Audit trail required for all access
2. **Multi-tenancy**: State-level isolation (Zamfara users can't see Kano data)
3. **Zero downtime**: Osun chatbot must stay online during migration
4. **Backward compatibility**: Existing API keys must work during transition

**Regulatory Constraints:**
1. Nigeria Data Protection Regulation (NDPR) - data minimization
2. Healthcare Information System Practice Guidelines (HISPN)

---

### Q4: What complexity is INHERITED vs NECESSARY?

| Mechanism | Inherited | Necessary | Rationale |
|-----------|-----------|-----------|-----------|
| Database lookup on every request | ✅ Inherited | ❌ Not needed | JWT is stateless |
| HS256 (shared secret) | ✅ Inherited | ❌ RS256 better | Key rotation pain |
| Multiple key formats | ✅ Inherited | ❌ One format | Operational simplicity |
| Role-based claims | ❌ Necessary | ✅ Yes | Principle of least privilege |
| Expiration | ❌ Necessary | ✅ Yes | Compromise recovery |
| Per-state isolation | ❌ Necessary | ✅ Yes | Regulatory requirement |

---

### Q5: What would make this FAIL catastrophically?

**Failure Modes:**

1. **Private key compromise**
   - All services trust the same key
   - Attacker can forge any token
   - Mitigation: Key rotation, short expiration, HSM for production

2. **Clock skew causing mass rejection**
   - JWT exp validation is time-based
   - Mitigation: NTP sync, clock skew tolerance (60s leeway)

3. **Algorithm confusion attack**
   - Attacker changes `alg: none` or `alg: HS256`
   - Mitigation: Explicit allowlist: only RS256

4. **Backwards compatibility break**
   - Old API keys suddenly stop working
   - Production chatbot goes down
   - Mitigation: Dual acceptance period (30 days)

5. **Key rotation downtime**
   - Rotating private key invalidates all active tokens
   - Mitigation: Dual-key acceptance during rotation window

---

### Q6: How can this be REDUCED to its minimal form?

**Minimal JWT Claims:**
```json
{
  "sub": "user_id",           // Subject (who)
  "roles": ["clinical:read"], // Permissions (what)
  "state_code": "OSU",        // Tenant isolation (where)
  "iat": 1704067200,          // Issued at (when)
  "exp": 1704070800           // Expires (security)
}
```

**Minimal Verification Flow:**
1. Extract JWT from Authorization header
2. Verify signature with public key (RS256)
3. Validate expiration
4. Check required roles/permissions
5. Return authenticated context

**What We Remove:**
- ❌ Database lookups on every request
- ❌ Session management
- ❌ Complex OAuth flows
- ❌ Certificate management

---

### Q7: What are we ASSUMING that might not be true?

| Assumption | Challenge | Validation |
|------------|-----------|------------|
| All services can use the same JWT library | Python/Node/Java variants exist | Use standard PyJWT |
| RS256 performance is acceptable | Asymmetric crypto is slower | Benchmark: <1ms per verify |
| Services can share public keys | Network partition possible | Local key cache with refresh |
| 30-day migration is sufficient | Legacy clients may not update | Telemetry on key usage |
| JWT size won't cause header bloat | Large role lists possible | Compress roles, limit scope |
| Clock sync is reliable | VMs can drift | 60-second leeway |

---

### Q8: What threat model actually applies to HIVA?

**Realistic Threats (High Priority):**
1. **Insider threat**: Staff accessing data outside their state
2. **Token theft**: Stolen laptop with valid JWT
3. **API key leak**: Keys committed to GitHub
4. **Privilege escalation**: User gaining admin rights

**Theoretical Threats (Lower Priority):**
1. **Nation-state actor**: Unlikely for Nigerian state health AI
2. **Quantum computing**: RSA-2048 will hold for years
3. **Side-channel attacks**: Not in our threat model

**Implication:** Focus on role-based access, token expiration, and audit trails rather than military-grade crypto.

---

## Summary: Fundamental Truths Identified

1. **Authentication = Identity + Permission verification** (nothing more)
2. **JWT with RS256** is the minimal viable mechanism (stateless, asymmetric)
3. **Role claims enable least-privilege** (clinical:read vs admin:sql)
4. **30-day backward compatibility** prevents downtime
5. **Audit logging** satisfies compliance without complexity

## Design Decisions from First Principles

| Decision | Rationale |
|----------|-----------|
| RS256 (not HS256) | Key rotation without reconfiguring all services |
| Role-based claims | Principle of least privilege |
| State claim in JWT | Multi-tenancy without DB lookup |
| 1-hour expiration | Balance security vs UX |
| Dual-key rotation | Zero-downtime key rotation |
| Backward compat layer | Existing API keys map to JWT claims |
