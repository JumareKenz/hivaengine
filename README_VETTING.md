# HIVA AI Vetting Service

**Production-grade AI-assisted claims vetting microservice for HMO/NHIA systems**

Version: 1.0.0  
Powered by: AWS Bedrock Claude Sonnet 4.5

---

## Overview

The AI Vetting Service provides automated, AI-augmented validation of health insurance claims. External systems (e.g., Claimify) call this service when a claims officer triggers an "AI Vet" check on a claim. The service performs four deterministic vetting checks and optionally generates an AI-powered recommendation.

**Key Features:**
- ✅ **Read-only** — Never modifies claims data
- ✅ **Fast** — 200-500ms response time (deterministic checks), up to 15s with AI
- ✅ **Secure** — X-API-Key authentication, encrypted database connections
- ✅ **Resilient** — Graceful fallback when LLM unavailable
- ✅ **Multi-tenant** — Supports multiple organizations with isolated databases

---

## Architecture

```
┌─────────────┐
│  Claimify   │  (or other HMO system)
│  UI/System  │
└──────┬──────┘
       │ POST /api/v1/vetting/claim
       │ X-API-Key: cp_xxxxx
       ▼
┌──────────────────────────────────────┐
│   HIVA Chatbot Platform (Port 8400)  │
│                                       │
│  ┌────────────────────────────────┐  │
│  │   Vetting Router               │  │
│  │   /api/v1/vetting/claim        │  │
│  └────────┬───────────────────────┘  │
│           │                           │
│  ┌────────▼───────────────────────┐  │
│  │   VettingEngine                │  │
│  │   - Orchestrates workflow      │  │
│  │   - Calls data loader          │  │
│  │   - Runs checks                │  │
│  │   - Invokes LLM                │  │
│  └────────┬───────────────────────┘  │
│           │                           │
│  ┌────────▼───────────────────────┐  │
│  │   VettingDataLoader            │  │
│  │   - Queries HIP database       │  │
│  │   - Fetches claim, tariffs,    │  │
│  │     enrollee, drugs            │  │
│  └────────┬───────────────────────┘  │
│           │                           │
└───────────┼───────────────────────────┘
            │
    ┌───────▼──────────┐
    │  Org HIP         │
    │  Database        │
    │  (claims,        │
    │   tariffs,       │
    │   enrollees)     │
    └──────────────────┘

    ┌──────────────────┐
    │  AWS Bedrock     │
    │  Claude Sonnet   │
    │  4.5 (optional)  │
    └──────────────────┘
```

---

## Configuration

### Environment Variables

Add these to `/opt/hiva/services/ai/chatbot_platform/.env`:

```bash
# AWS Bedrock Configuration (required for AI recommendations)
AWS_ACCESS_KEY_ID=AKIAXXXXXXXXXXXXXXXX
AWS_SECRET_ACCESS_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
AWS_DEFAULT_REGION=us-east-1

# Vetting Service Configuration
VETTING_PRICE_TOLERANCE_PCT=0
VETTING_BEDROCK_TIMEOUT_SECONDS=15
VETTING_DEFAULT_CHECKS=price,dosage,eligibility,drug_flags
```

**Notes:**
- `VETTING_PRICE_TOLERANCE_PCT`: Allowed price variance (0 = exact match required)
- `VETTING_BEDROCK_TIMEOUT_SECONDS`: Max time to wait for LLM response
- If AWS credentials are not set, AI recommendations will use rule-based fallback

### Database Schema Requirements

The vetting service expects the following tables in the organization's HIP database:

**Required Tables:**
- `claims` — Claim header (claim_id, enrollee_id, claim_date, total_amount, status)
- `claim_items` — Line items (service_code, drug_code, quantity, unit_price, days_supply)
- `enrollees` — Member records (enrollee_id, plan_id, status, enrollment_date, termination_date)
- `plans` — Benefit plans (plan_id, plan_name, coverage_rules)
- `tariffs` — Approved pricing (service_code, approved_price, effective_date)
- `drugs` — Drug catalog (drug_code, drug_name, is_generic, requires_prior_auth, restrictions)

**Schema Flexibility:**
The data loader uses SQL query constants that can be customized per organization if table/column names differ. See `app/services/vetting/data_loader.py` for query templates.

---

## API Reference

### POST /api/v1/vetting/claim

Vet a claim using AI-assisted validation checks.

**Authentication:** X-API-Key header (required)

**Request Body:**
```json
{
  "claim_id": "CLM-2026-12345",
  "org_id": "optional-uuid",
  "connection_id": "optional-uuid",
  "options": {
    "include_ai_recommendation": true,
    "checks": ["price", "dosage", "eligibility", "drug_flags"]
  }
}
```

**Response (200 OK):**
```json
{
  "claim_id": "CLM-2026-12345",
  "org_id": "uuid",
  "vetting_status": "QUERY",
  "checks": [
    {
      "check_name": "price_comparison",
      "status": "QUERY",
      "submitted_value": 15000,
      "recommended_value": 12000,
      "variance": 25.0,
      "remark_code": "PRICE_EXCEEDS_TARIFF",
      "remark_text": "Line 1: Submitted price 15000.00 exceeds tariff 12000.00 by 25.0%",
      "details": {
        "line_id": 1,
        "service_code": "SVC-001",
        "quantity": 1,
        "line_total_submitted": 15000,
        "line_total_approved": 12000
      }
    }
  ],
  "claim_summary": {
    "claim_id": "CLM-2026-12345",
    "enrollee_id": "ENR-789",
    "facility": "General Hospital",
    "total_submitted_amount": 45000,
    "total_recommended_amount": 42000,
    "service_line_count": 2,
    "service_lines": [...]
  },
  "ai_recommendation": {
    "narrative": "⚠️ FLAGGED: Price variance on 1 service line requires review. Enrollee eligibility confirmed.",
    "overall_recommendation": "QUERY",
    "confidence": "MEDIUM",
    "key_concerns": ["Price exceeds tariff by 25%"],
    "generated_by": "claude-sonnet-4-5 via bedrock"
  },
  "metadata": {
    "vetting_id": "uuid",
    "timestamp": "2026-06-16T14:30:45.123Z",
    "duration_ms": 237,
    "checks_run": ["price", "dosage", "eligibility", "drug_flags"]
  }
}
```

**Error Responses:**
- `400` — Invalid request (e.g., malformed claim_id)
- `401` — Missing or invalid API key
- `404` — Claim not found in database
- `422` — Database connection unavailable or query failed
- `429` — Rate limit exceeded
- `500` — Internal server error

### GET /api/v1/vetting/health

Health check for vetting service.

**Response:**
```json
{
  "service": "vetting",
  "status": "healthy",
  "aws_bedrock_configured": true,
  "default_checks": "price,dosage,eligibility,drug_flags",
  "price_tolerance_pct": "0"
}
```

---

## Vetting Checks

### 1. Price Comparison (`price`)

Compares each service line's submitted price against the approved tariff.

**Pass:** Price within tolerance (default 0%)  
**Query:** Price exceeds tolerance by ≤15%  
**Fail:** Price exceeds tolerance by >15%

**Remark Codes:**
- `PRICE_WITHIN_TOLERANCE`
- `PRICE_EXCEEDS_TARIFF`
- `PRICE_BELOW_TARIFF`
- `NO_TARIFF`
- `NO_PRICE`

### 2. Dosage Validation (`dosage`)

Validates drug dosage, days supply, and quantity consistency.

**Pass:** Dosage clinically appropriate  
**Query:** Incomplete data or high quantity per day  
**Fail:** Invalid days supply or quantity

**Remark Codes:**
- `DOSAGE_VALID`
- `INVALID_DAYS_SUPPLY`
- `HIGH_QUANTITY_PER_DAY`
- `INCOMPLETE_DOSAGE_DATA`
- `DRUG_NOT_IN_CATALOG`

### 3. Eligibility Check (`eligibility`)

Verifies enrollee status and coverage at time of service.

**Pass:** Enrollee active and covered  
**Fail:** Inactive, service before enrollment, or after termination

**Remark Codes:**
- `ELIGIBLE`
- `ENROLLEE_NOT_ACTIVE`
- `SERVICE_BEFORE_ENROLLMENT`
- `SERVICE_AFTER_TERMINATION`
- `DEPENDANT_NOT_ELIGIBLE`

### 4. Drug Flag Check (`drug_flags`)

Identifies restricted drugs requiring authorization.

**Pass:** No restricted drugs  
**Query:** High-cost biologic, controlled substance, or brand with generic available  
**Fail:** Requires prior authorization

**Remark Codes:**
- `NO_RESTRICTIONS`
- `REQUIRES_PRIOR_AUTH`
- `HIGH_COST_BIOLOGIC`
- `CONTROLLED_SUBSTANCE`
- `BRAND_WITH_GENERIC_AVAILABLE`
- `DUPLICATE_DRUG_CLASS`

---

## Testing

### Run Unit Tests

```bash
cd /opt/hiva/services/ai/chatbot_platform
source venv/bin/activate

# Run all vetting tests
pytest tests/vetting/ -v

# Run specific test file
pytest tests/vetting/test_checks_price.py -v

# Run with coverage
pytest tests/vetting/ --cov=app/services/vetting --cov-report=html
```

### Manual Testing

```bash
# Set API key
export API_KEY="cp_xxxxxxxxxxxxx"

# Test vetting endpoint
curl -X POST http://localhost:8400/api/v1/vetting/claim \
  -H "X-API-Key: ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "CLM-2026-12345",
    "options": {
      "include_ai_recommendation": true,
      "checks": ["price", "eligibility"]
    }
  }' | jq .

# Health check
curl http://localhost:8400/api/v1/vetting/health | jq .
```

---

## API Key Management

### Issuing a New API Key for Claimify

1. **Generate API key** (platform admin operation):
   ```bash
   # Connect to chatbot_platform database
   psql -U hiva -d chatbot_platform

   # Generate key (use Python to hash)
   python3 -c "import hashlib, secrets; key = f'cp_{secrets.token_urlsafe(32)}'; print(f'Key: {key}'); print(f'Hash: {hashlib.sha256(key.encode()).hexdigest()}')"
   ```

2. **Insert into database:**
   ```sql
   INSERT INTO api_keys (organization_id, key_hash, name, is_active, created_at)
   VALUES (
       '<claimify-org-uuid>',
       '<hash-from-step-1>',
       'Claimify Claims Vetting Integration',
       true,
       NOW()
   );
   ```

3. **Provide the raw key** (from step 1) to Claimify via secure channel

4. **Test the key:**
   ```bash
   curl -H "X-API-Key: cp_xxxxx" http://localhost:8400/api/v1/vetting/health
   ```

### Rotating an API Key

1. Generate new key (step 1 above)
2. Insert new key into database
3. Provide new key to Claimify
4. Wait for Claimify to update their configuration (grace period: 7 days)
5. Deactivate old key:
   ```sql
   UPDATE api_keys
   SET is_active = false
   WHERE key_hash = '<old-key-hash>';
   ```

---

## Performance

**Typical Response Times:**
- Deterministic checks only: 200-500ms
- With AI recommendation (Bedrock): 1-3s
- Bedrock timeout (fallback): 15s

**Concurrency:**
- Inherits chatbot_platform rate limiting (60 req/min default)
- Database connection pooling: 10 connections, 20 max overflow
- Bedrock calls are async and non-blocking

**Scalability:**
- Stateless service (no local cache or session state)
- Horizontal scaling: Add more uvicorn workers
- Database queries use batch fetching (2-6 queries per vetting)

---

## Troubleshooting

### Common Issues

**1. Claim not found (404)**
- Verify `claim_id` exists in org database
- Check database connection is active (`/api/v1/vetting/health`)
- Ensure org_id matches the API key's organization

**2. AWS Bedrock error**
- Verify `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are set
- Check IAM permissions for `bedrock:InvokeModel`
- Verify `AWS_DEFAULT_REGION` is correct (Bedrock regions: us-east-1, us-west-2)
- If Bedrock unavailable, service falls back to rule-based recommendations

**3. Database connection error (422)**
- Check org has a registered database connection
- Verify connection credentials are not expired
- Test connection health via `/api/v1/agency/connections` endpoints

**4. Rate limit exceeded (429)**
- Reduce request frequency
- Contact HIVA admin to increase org-specific rate limits

### Logging

All vetting requests are logged at INFO level:

```
[vetting_id] Starting vetting for claim CLM-xxx, org uuid
[vetting_id] Loading claim data
[vetting_id] Loaded claim CLM-xxx, enrollee ENR-xxx
[vetting_id] Running vetting checks: {'price', 'dosage', 'eligibility', 'drug_flags'}
[vetting_id] Generating AI recommendation
[vetting_id] Vetting complete: QUERY, 8 checks, 345ms
```

**PII Protection:** No claim content, enrollee names, or sensitive fields are logged.

View logs:
```bash
tail -f /opt/hiva/services/ai/chatbot_platform/server.log | grep vetting
```

---

## Assumptions & Limitations

### Assumptions

1. **Database Schema:** Queries assume standard table/column names (claims, claim_items, enrollees, etc.). Schema customization requires updating `data_loader.py` query constants.

2. **Tariff Currency:** All prices assumed to be in NGN (Nigerian Naira).

3. **Date Formats:** Service dates expected as ISO8601 (YYYY-MM-DD) or common formats (DD/MM/YYYY, MM/DD/YYYY).

4. **Connection Manager:** Uses existing `DynamicConnectionManager` pattern — org databases must be registered via `/api/v1/agency/connections` endpoints.

5. **Read-Only:** Service never writes to claims database. Claimify is responsible for persisting vetting results.

### Limitations

1. **Drug Dosage Validation:** Simplified logic — does not parse complex dosage formats or perform deep pharmacological checks. Flag list (HIGH_COST_BIOLOGICS, CONTROLLED_SUBSTANCES) is static seed data.

2. **Plan Coverage:** Does not deeply parse `coverage_rules` JSON — future enhancement needed for complex benefit package validation.

3. **Diagnosis Codes:** Does not validate diagnosis codes (ICD-10) or service-to-diagnosis appropriateness.

4. **Duplicate Claims:** Does not check for duplicate submissions — expected to be handled by HIP system.

5. **AI Hallucination Risk:** AI recommendations are synthetic and may contain errors — always marked with disclaimer ("AI-generated").

---

## Support

**Documentation:** This file + `/opt/hiva/CLAIMIFY_AI_VET_ENDPOINT_INVESTIGATION_AND_PLAN.md`

**Code Location:** `/opt/hiva/services/ai/chatbot_platform/app/services/vetting/`

**Issues:** Report via HIVA support channels

**Maintenance:** HIVA Backend Team

---

**Version History:**
- v1.0.0 (2026-06-16) — Initial production release
