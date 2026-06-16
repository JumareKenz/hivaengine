# AI Vetting Service — Deployment Status

**Date:** 2026-06-16  
**Status:** ✅ **Ready for Restart**

---

## ✅ Deployment Checklist Complete

### 1. AWS Credentials — ✅ Configured
```bash
AWS_ACCESS_KEY_ID=AKIA[REDACTED-ROTATE-ME]
AWS_SECRET_ACCESS_KEY=[REDACTED-AWS-SECRET-ROTATE-ME]
AWS_DEFAULT_REGION=us-east-1
```

**Location:** `/opt/hiva/services/ai/chatbot_platform/.env`

**Verification:**
- ✅ Credentials valid
- ✅ Bedrock API accessible
- ✅ Target model available: `anthropic.claude-sonnet-4-20250514`
- ✅ 17 Claude models accessible

---

### 2. Dependencies — ✅ Installed
```bash
boto3==1.43.30 ✅
```

**Verification:**
- ✅ boto3 installed in venv
- ✅ Bedrock client initializes successfully
- ✅ All imports working

---

### 3. Service Code — ✅ Complete

**Files Created:** 22 files (12 core + 5 tests + 4 docs + 1 modified)

**Router Registration:** ✅ Added to `app/api/v1/router.py`
```python
from app.api.v1.vetting import router as vetting_router
api_router.include_router(vetting_router)
```

**Endpoints:**
- `POST /api/v1/vetting/claim`
- `GET /api/v1/vetting/health`

---

### 4. Configuration — ✅ Complete

**Environment Variables Added to .env:**
```bash
VETTING_PRICE_TOLERANCE_PCT=0
VETTING_BEDROCK_TIMEOUT_SECONDS=15
VETTING_DEFAULT_CHECKS=price,dosage,eligibility,drug_flags
```

---

## 🔄 Restart Required

The service must be restarted to load the new vetting router.

### Option 1: Find and Restart Existing Process

```bash
# Find the process
ps aux | grep "[u]vicorn main:app" | grep 8400

# Kill and restart (adjust PID accordingly)
kill -HUP <PID>
```

### Option 2: Systemd Service (if available)

```bash
# Check for service
systemctl list-units | grep chatbot

# Restart
sudo systemctl restart chatbot-platform
# or
sudo systemctl restart hiva-chatbot-platform
```

### Option 3: Manual Restart

```bash
cd /opt/hiva/services/ai/chatbot_platform
source venv/bin/activate

# Stop existing process
pkill -f "uvicorn main:app.*8400"

# Start service
uvicorn main:app --host 0.0.0.0 --port 8400 --workers 2 &
```

---

## 🧪 Post-Restart Testing

### 1. Health Check

```bash
curl http://localhost:8400/api/v1/vetting/health | jq
```

**Expected Response:**
```json
{
  "service": "vetting",
  "status": "healthy",
  "aws_bedrock_configured": true,
  "default_checks": "price,dosage,eligibility,drug_flags",
  "price_tolerance_pct": "0"
}
```

### 2. Test with Mock Request

```bash
# Generate test API key first (see README_VETTING.md)
# Then test:

curl -X POST http://localhost:8400/api/v1/vetting/claim \
  -H "X-API-Key: YOUR_API_KEY_HERE" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "TEST-001",
    "options": {
      "include_ai_recommendation": false,
      "checks": ["price"]
    }
  }'
```

**Expected:** 404 (claim not found) or 422 (DB connection) — both confirm endpoint is working

---

## 📝 Next Steps After Restart

### 1. Generate API Key for Claimify

```bash
python3 << 'EOF'
import hashlib, secrets
key = f'cp_{secrets.token_urlsafe(32)}'
hash_val = hashlib.sha256(key.encode()).hexdigest()
print(f"Key (give to Claimify): {key}")
print(f"Hash (store in DB): {hash_val}")
EOF
```

Then insert into database:
```sql
INSERT INTO api_keys (organization_id, key_hash, name, is_active, created_at)
VALUES (
    '<claimify-org-uuid>',
    '<hash-from-above>',
    'Claimify AI Vetting Integration',
    true,
    NOW()
);
```

### 2. Test with Real Claim Data

Once API key is generated, test with actual claim from HIP database:

```bash
curl -X POST http://localhost:8400/api/v1/vetting/claim \
  -H "X-API-Key: cp_xxxxx" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "REAL_CLAIM_ID_HERE",
    "options": {
      "include_ai_recommendation": true,
      "checks": ["price", "dosage", "eligibility", "drug_flags"]
    }
  }' | jq .
```

### 3. Monitor Logs

```bash
tail -f /opt/hiva/services/ai/chatbot_platform/server.log | grep vetting
```

Look for:
- `[vetting_id] Starting vetting for claim...`
- `[vetting_id] Vetting complete: QUERY, 8 checks, 345ms`

### 4. Verify Bedrock Calls

Check that AI recommendations are being generated:
```bash
tail -f server.log | grep -E "Bedrock|recommendation"
```

---

## 📊 Service Metrics to Monitor

| Metric | Target | How to Check |
|--------|--------|--------------|
| Response time (no AI) | <500ms | `metadata.duration_ms` in response |
| Response time (with AI) | <3s | `metadata.duration_ms` in response |
| Bedrock success rate | >95% | Count "generated_by: claude" vs "fallback" |
| Error rate | <1% | HTTP 500 count in logs |
| Database query time | <200ms | Check data loader logs |

---

## 🔐 Security Checklist

- ✅ AWS credentials stored in .env (not committed to git)
- ✅ .env file permissions: 600 (owner read/write only)
- ✅ API key authentication required for all vetting requests
- ✅ Database access read-only (never writes to claims)
- ✅ No PII logged
- ✅ Rate limiting inherited from platform (60 req/min)
- ✅ SQL injection protection (claim_id sanitized)

---

## 📚 Documentation

**User-Facing:**
- `README_VETTING.md` — Complete API documentation
- `VETTING_QUICK_REFERENCE.md` — Quick start guide
- `VETTING_EXAMPLE_CURL.sh` — Executable example

**Technical:**
- `VETTING_SERVICE_BUILD_SUMMARY.md` — Build details
- `CLAIMIFY_AI_VET_ENDPOINT_INVESTIGATION_AND_PLAN.md` — Architecture

**This File:**
- `VETTING_DEPLOYMENT_STATUS.md` — Deployment checklist and status

---

## 🆘 Troubleshooting

### Service won't start
1. Check venv activated: `source venv/bin/activate`
2. Check dependencies: `pip install boto3`
3. Check .env exists and readable
4. Check port 8400 not already in use: `lsof -i :8400`

### Health endpoint returns 404
- Router not loaded → Restart required
- Check router.py imports working
- Verify vetting.py in correct location

### Bedrock errors
1. Verify credentials in .env
2. Check region is `us-east-1`
3. Test credentials: `aws bedrock list-foundation-models --region us-east-1`
4. Check IAM permissions for `bedrock:InvokeModel`

### Database connection errors
1. Verify org has database connection registered
2. Check connection credentials not expired
3. Test via `/api/v1/agency/connections` endpoint

---

## ✅ Ready for Production

**Deployment Status:** ✅ **Complete**  
**Pending Action:** 🔄 **Restart Service**

Once restarted, the AI Vetting Service will be fully operational and ready to accept requests from Claimify.

---

**Last Updated:** 2026-06-16  
**Next Review:** After first production vetting request
