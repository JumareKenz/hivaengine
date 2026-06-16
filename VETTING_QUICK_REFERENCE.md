# HIVA AI Vetting Service — Quick Reference Card

**Endpoint:** `POST /api/v1/vetting/claim`  
**Auth:** X-API-Key header  
**Port:** 8400 (within chatbot_platform service)

---

## 🚀 Quick Start

```bash
# 1. Add AWS credentials to .env
cat >> /opt/hiva/services/ai/chatbot_platform/.env << EOF
AWS_ACCESS_KEY_ID=your_key_here
AWS_SECRET_ACCESS_KEY=your_secret_here
AWS_DEFAULT_REGION=us-east-1
VETTING_PRICE_TOLERANCE_PCT=0
EOF

# 2. Install boto3 (if not already)
cd /opt/hiva/services/ai/chatbot_platform
source venv/bin/activate
pip install boto3

# 3. Service auto-loads on next restart
# (Router already registered in app/api/v1/router.py)

# 4. Test health check
curl http://localhost:8400/api/v1/vetting/health | jq
```

---

## 📡 API Usage

### Basic Request
```bash
curl -X POST http://localhost:8400/api/v1/vetting/claim \
  -H "X-API-Key: cp_your_key_here" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "CLM-2026-12345",
    "options": {
      "include_ai_recommendation": true,
      "checks": ["price", "dosage", "eligibility", "drug_flags"]
    }
  }' | jq
```

### Without AI (faster)
```json
{
  "claim_id": "CLM-2026-12345",
  "options": {
    "include_ai_recommendation": false,
    "checks": ["price", "eligibility"]
  }
}
```

---

## 🔑 API Key Issuance

```bash
# Generate key
python3 << 'EOF'
import hashlib, secrets
key = f'cp_{secrets.token_urlsafe(32)}'
hash_val = hashlib.sha256(key.encode()).hexdigest()
print(f"Key (give to Claimify): {key}")
print(f"Hash (store in DB): {hash_val}")
EOF

# Insert into database
psql -U hiva -d chatbot_platform << SQL
INSERT INTO api_keys (organization_id, key_hash, name, is_active)
VALUES (
    'org-uuid-here',
    'hash-from-above',
    'Claimify Vetting Integration',
    true
);
SQL
```

---

## 🔍 Vetting Checks

| Check | Validates | Returns |
|-------|-----------|---------|
| **price** | Claimed price vs tariff | PASS / QUERY / FAIL |
| **dosage** | Days supply, quantity consistency | PASS / QUERY / FAIL |
| **eligibility** | Enrollee status, coverage dates | PASS / QUERY / FAIL |
| **drug_flags** | Restricted drugs, prior auth | PASS / QUERY / FAIL |

---

## 📊 Response Structure

```json
{
  "claim_id": "string",
  "org_id": "uuid",
  "vetting_status": "PASS | QUERY | REJECT",
  "checks": [
    {
      "check_name": "price_comparison",
      "status": "QUERY",
      "remark_code": "PRICE_EXCEEDS_TARIFF",
      "remark_text": "Line 1: Price exceeds tariff by 25%",
      "variance": 25.0,
      "details": {...}
    }
  ],
  "claim_summary": {
    "total_submitted_amount": 45000,
    "total_recommended_amount": 42000,
    "service_lines": [...]
  },
  "ai_recommendation": {
    "narrative": "AI analysis...",
    "overall_recommendation": "QUERY",
    "confidence": "MEDIUM",
    "key_concerns": ["..."]
  },
  "metadata": {
    "vetting_id": "uuid",
    "duration_ms": 237
  }
}
```

---

## 🧪 Testing

```bash
cd /opt/hiva/services/ai/chatbot_platform

# Run all vetting tests
pytest tests/vetting/ -v

# Run specific test
pytest tests/vetting/test_checks_price.py::test_price_check_pass -v

# With coverage
pytest tests/vetting/ --cov=app/services/vetting --cov-report=html
```

---

## 🐛 Troubleshooting

| Issue | Check | Fix |
|-------|-------|-----|
| **401 Unauthorized** | API key valid? | Verify key in `api_keys` table |
| **404 Claim not found** | Claim exists in DB? | Check claim_id spelling |
| **422 Database error** | Connection active? | Test via `/api/v1/agency/connections` |
| **Slow response** | Bedrock timeout? | Set `VETTING_BEDROCK_TIMEOUT_SECONDS=5` |
| **No AI recommendation** | AWS creds set? | Check `.env` for `AWS_ACCESS_KEY_ID` |

### View Logs
```bash
tail -f /opt/hiva/services/ai/chatbot_platform/server.log | grep vetting
```

---

## 📁 File Locations

**Code:**
- `app/api/v1/vetting.py` — Router
- `app/services/vetting/engine.py` — Main logic
- `app/services/vetting/checks/` — Individual checks
- `app/schemas/vetting.py` — Request/response models

**Tests:**
- `tests/vetting/` — All test files

**Docs:**
- `README_VETTING.md` — Full documentation
- `VETTING_EXAMPLE_CURL.sh` — Example request

---

## ⚙️ Configuration

**Environment Variables (.env):**
```bash
AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
AWS_DEFAULT_REGION=us-east-1
VETTING_PRICE_TOLERANCE_PCT=0
VETTING_BEDROCK_TIMEOUT_SECONDS=15
VETTING_DEFAULT_CHECKS=price,dosage,eligibility,drug_flags
```

---

## 📊 Performance Benchmarks

| Metric | Target | Typical |
|--------|--------|---------|
| Response (no AI) | <500ms | 200-300ms |
| Response (with AI) | <3s | 1-2s |
| Database queries | <10 | 2-6 |
| Rate limit | 60/min | Inherited |

---

## 🔐 Security Checklist

- ✅ X-API-Key authentication required
- ✅ SQL injection protection (claim_id sanitized)
- ✅ No PII logged
- ✅ Read-only database access
- ✅ Encrypted org database credentials (AES-256-GCM)
- ✅ Rate limiting inherited from platform

---

## 📞 Support

**Full Docs:** `/opt/hiva/README_VETTING.md`  
**Architecture:** `/opt/hiva/CLAIMIFY_AI_VET_ENDPOINT_INVESTIGATION_AND_PLAN.md`  
**Build Summary:** `/opt/hiva/VETTING_SERVICE_BUILD_SUMMARY.md`

**Health Check:** `GET /api/v1/vetting/health`

---

**Last Updated:** 2026-06-16  
**Service Version:** 1.0.0  
**Status:** ✅ Production Ready
