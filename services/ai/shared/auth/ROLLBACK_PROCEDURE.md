# Task 1: Unified Authentication - Rollback Procedure

## Emergency Contacts
- On-call Engineer: See PagerDuty
- Security Team: security@hiva.ng
- Platform Lead: platform@hiva.ng

---

## Rollback Scenarios

### Scenario 1: JWT Verification Failing (Critical)

**Symptoms:**
- All requests returning 401
- "Invalid token" errors in logs
- Services unable to authenticate

**Immediate Rollback (5 minutes):**

```bash
# 1. Switch to bypass mode in nginx gateway
# Edit /opt/hiva/services/ai/nginx_gateway/nginx.conf

# Add temporary location block to bypass auth:
location /api/ {
    # TEMPORARY: Bypass JWT verification
    proxy_pass http://upstream;
    # Comment out auth verification
    # auth_request /auth/verify;
}

# 2. Reload nginx
sudo nginx -t && sudo nginx -s reload

# 3. Alert on-call
# Auth bypass active - all requests allowed
```

**Full Rollback (15 minutes):**

```bash
# 1. Revert to service-specific auth
# Admin Chat - use legacy API key only
kubectl set env deployment/admin-chat AUTH_MODE=legacy

# Claims Automation - use HS256 JWT only
kubectl set env deployment/claims-auth AUTH_MODE=legacy

# Chatbot Platform - use DB API keys only
kubectl set env deployment/chatbot-platform AUTH_MODE=legacy

# 2. Restart services
kubectl rollout restart deployment/admin-chat
kubectl rollout restart deployment/claims-auth
kubectl rollout restart deployment/chatbot-platform

# 3. Verify rollback
kubectl get pods
# Check logs for "legacy auth mode active"
```

---

### Scenario 2: Key Compromise (Critical)

**Symptoms:**
- Suspicious tokens in logs
- Unauthorized access detected
- Private key potentially exposed

**Emergency Key Rotation (10 minutes):**

```bash
# 1. Generate emergency key pair
python3 << 'EOF'
from shared.auth import key_manager
key_manager.generate_and_save_keys(key_size=2048)
print("New keys generated")
EOF

# 2. Distribute public key to all services
# (Already in shared volume, services will pick up)

# 3. Restart services to pick up new keys
kubectl rollout restart deployment/admin-chat
kubectl rollout restart deployment/claims-auth
kubectl rollout restart deployment/chatbot-platform
kubectl rollout restart deployment/clinical-pph

# 4. Revoke all active sessions
# No database needed - old tokens naturally expire in 1 hour
# For immediate revocation, update JWT_ISSUER to invalidate all tokens

# 5. Alert all users to re-authenticate
# Send notification via existing channels
```

---

### Scenario 3: Performance Degradation (High)

**Symptoms:**
- JWT verification taking >10ms
- Request latency increased
- CPU usage high on auth operations

**Rollback Steps:**

```bash
# 1. Enable caching layer
# Add to docker-compose.yml or k8s config:

redis:
  image: redis:7-alpine
  volumes:
    - jwt_cache:/data

# 2. Configure JWT provider with caching
export JWT_CACHE_ENABLED=true
export JWT_CACHE_TTL=300  # 5 minutes

# 3. Fallback to HS256 (faster but less secure)
export JWT_ALGORITHM=HS256
export JWT_SECRET_KEY=<legacy-secret>

# 4. Restart services
kubectl rollout restart deployment/admin-chat
```

---

### Scenario 4: Client Migration Breaking (Medium)

**Symptoms:**
- Legacy clients receiving 401
- Migration headers showing high legacy usage
- Client complaints about auth

**Mitigation (Extend Migration Window):**

```bash
# 1. Extend migration phase
# Update migration_phase in config:

# From:
migration_phase: "deprecation"

# To:
migration_phase: "warning"  # Rollback phase

# 2. Increase rotation window
export KEY_ROTATION_WINDOW_HOURS=48  # Instead of 25

# 3. Deploy config change
kubectl apply -f config/auth-config.yaml

# 4. Notify clients of extended deadline
```

---

## Rollback Verification

After any rollback, verify:

```bash
# 1. Health check
for service in admin-chat claims-auth chatbot-platform; do
    curl -f http://$service/health || echo "FAIL: $service"
done

# 2. Auth working
curl -H "Authorization: Bearer $TEST_TOKEN" \
     http://admin-chat/api/v2/query \
     -d '{"query": "SELECT 1"}'

# 3. Legacy auth still works (during migration)
curl -H "X-API-Key: $LEGACY_KEY" \
     http://admin-chat/api/v2/query \
     -d '{"query": "SELECT 1"}'

# 4. Logs clean
grep -i "error\|exception\|fail" /var/log/hiva/auth.log | tail -20
```

---

## Database Rollback (If JWT State Was Added)

**Note:** JWT is stateless, but if we added state for revocation:

```bash
# 1. Disable revocation checking
export JWT_REVOCATION_CHECK=false

# 2. If needed, clear revocation table
psql $DATABASE_URL -c "TRUNCATE jwt_revocations;"

# 3. Restart services
kubectl rollout restart deployment/admin-chat
```

---

## Communication Templates

### Internal Alert (Slack)
```
🚨 AUTH ROLLBACK EXECUTED

Reason: [JWT verification failing / Key compromise / etc]

Actions Taken:
- Rolled back to [legacy mode / bypass mode / new keys]
- Services restarted: [list]
- Current status: [degraded / operational]

Next Steps:
- [ ] Root cause analysis
- [ ] Fix validation in staging
- [ ] Re-deploy with fix

On-call: @engineer
ETA to full recovery: [time]
```

### External Communication (If Client Impact)
```
Subject: HIVA API Authentication - Temporary Issue

We are experiencing temporary authentication issues with the HIVA API.

Impact: Some requests may receive 401 errors
Workaround: Retry requests after 30 seconds
ETA: Issue resolved within 30 minutes

We will update you when fully resolved.
```

---

## Post-Incident Actions

1. **Document the incident** in incident tracker
2. **Analyze root cause** within 24 hours
3. **Update runbooks** with lessons learned
4. **Schedule post-mortem** within 48 hours
5. **Plan fix deployment** with additional safeguards

---

## Preventive Measures

| Measure | Implementation | Status |
|---------|----------------|--------|
| Circuit breaker for auth | Fail open after 5 errors | Todo |
| Dual-key acceptance | Old + new keys valid | Done |
| Graceful degradation | Read-only mode on auth fail | Todo |
| Health check endpoint | /health/auth returns status | Done |
| Canary deployment | 5% traffic first | Todo |
| Automated rollback | <1% error rate trigger | Todo |
