# HIVA AI Vetting Service - Response Structure

**Date:** 2026-06-16  
**Status:** Production Documentation

---

## Complete Response Structure

Every vetting response includes **human-readable reasons** for all checks.

```json
{
  "claim_id": "3714920568",
  "org_id": "e786d767-7e7b-48d5-bc4a-723a0a7df580",
  
  // Overall vetting decision
  "vetting_status": "PASS|QUERY|REJECT",
  
  // Detailed check results - EACH CHECK INCLUDES A REASON
  "checks": [
    {
      "check_name": "price_comparison",
      "status": "PASS|QUERY|FAIL",
      
      // ✅ REASON FIELD - Full sentence explanation
      "reason": "The submitted price of ₦2,800.00 for service 1545 on line 767 exceeds the approved tariff of ₦700.00 by 300.0%, resulting in an overcharge of ₦2,100.00 per unit.",
      
      // Supporting fields
      "submitted_value": 2800.0,
      "recommended_value": 700.0,
      "variance": 300.0,
      "remark_code": "PRICE_EXCEEDS_TARIFF",
      "remark_text": "Line 767: Submitted price 2800.00 exceeds tariff 700.00 by 300.0%",
      
      // Additional context
      "details": {
        "line_id": 767,
        "service_code": 1545,
        "quantity": 1.0,
        "line_total_submitted": 2800.0,
        "line_total_approved": 700.0,
        "effective_date": "2024-03-02T13:15:37"
      }
    }
  ],
  
  // High-level claim summary
  "claim_summary": {
    "claim_id": "CLM7053428196",
    "enrollee_id": "308814",
    "facility": "Unknown",
    "total_submitted_amount": 102080.0,
    "total_recommended_amount": 90700.0,
    "service_line_count": 13,
    "service_lines": [...]
  },
  
  // Optional AI recommendation (when enabled)
  "ai_recommendation": {
    "narrative": "2 critical issues identified. Claim requires rejection or significant adjustment.",
    "overall_recommendation": "REJECT",
    "confidence": "HIGH|MEDIUM|LOW",
    "key_concerns": [
      "Line 767: Submitted price 2800.00 exceeds tariff 700.00 by 300.0%",
      "Line 768: Submitted price 3000.00 exceeds tariff 1000.00 by 200.0%"
    ],
    "generated_by": "aws_bedrock_claude_sonnet_4_5 | rule-based fallback"
  },
  
  // Metadata
  "metadata": {
    "vetting_id": "10546eb0-93d4-48bd-a2ca-756417aa0276",
    "timestamp": "2026-06-16T01:14:48.593871+00:00",
    "duration_ms": 2936,
    "checks_run": ["eligibility", "price", "drug_flags", "dosage"]
  }
}
```

---

## Key Feature: Human-Readable Reasons

### ✅ Every Check Includes a "reason" Field

**Purpose:** Provides clear, actionable explanation for each vetting decision.

**Characteristics:**
- ✅ **Full sentences** with proper grammar
- ✅ **Interpolated values** (prices, dates, drug names, percentages)
- ✅ **Professional tone**
- ✅ **Actionable guidance**
- ✅ **Context-specific** (line numbers, service codes, enrollee IDs)

---

## Reason Examples by Check Type

### 1. Price Comparison - PASS

```json
{
  "check_name": "price_comparison",
  "status": "PASS",
  "reason": "The submitted price of ₦1,500.00 for service 1619 on line 760 is within acceptable range of the approved tariff (₦1,500.00)."
}
```

### 2. Price Comparison - FAIL (Overcharge)

```json
{
  "check_name": "price_comparison",
  "status": "FAIL",
  "reason": "The submitted price of ₦2,800.00 for service 1545 on line 767 exceeds the approved tariff of ₦700.00 by 300.0%, resulting in an overcharge of ₦2,100.00 per unit."
}
```

**Contains:**
- Submitted price: ₦2,800.00
- Service code: 1545
- Line number: 767
- Approved tariff: ₦700.00
- Variance: 300.0%
- Overcharge amount: ₦2,100.00

### 3. Price Comparison - QUERY (Missing Tariff)

```json
{
  "check_name": "price_comparison",
  "status": "QUERY",
  "reason": "No approved tariff found for service 3165 on line 774, submitted at ₦2,800.00. Manual review required."
}
```

### 4. Dosage Validation - PASS

```json
{
  "check_name": "dosage_validation",
  "status": "PASS",
  "reason": "The prescribed dosage for Ceftriaxone on line 774 (1 units over 2 days) is clinically appropriate."
}
```

**Contains:**
- Drug name: Ceftriaxone
- Line number: 774
- Quantity: 1 units
- Days supply: 2 days
- Clinical assessment: appropriate

### 5. Eligibility Check - PASS

```json
{
  "check_name": "eligibility_check",
  "status": "PASS",
  "reason": "Enrollee 308814 is active and fully covered under Unknown for services rendered on 2024-03-07 10:29:12."
}
```

**Contains:**
- Enrollee ID: 308814
- Status: active
- Plan: Unknown
- Service date: 2024-03-07 10:29:12

### 6. Eligibility Check - QUERY (Missing Enrollee)

```json
{
  "check_name": "eligibility_check",
  "status": "QUERY",
  "reason": "Enrollee/member data is not available in the system. Manual eligibility verification required."
}
```

### 7. Eligibility Check - FAIL (Inactive Enrollee)

```json
{
  "check_name": "eligibility_check",
  "status": "FAIL",
  "reason": "Enrollee 318436 has a status of 'inactive' and is not currently active in the health plan."
}
```

### 8. Drug Flag Check - PASS

```json
{
  "check_name": "drug_flag_check",
  "status": "PASS",
  "reason": "No restricted or high-risk drugs were identified in this claim. All medications are approved for standard processing."
}
```

### 9. Drug Flag Check - QUERY (Duplicate Drug Class)

```json
{
  "check_name": "drug_flag_check",
  "status": "QUERY",
  "reason": "Multiple drugs from the same therapeutic class 'ANALGESIC, ANTIPYRETICS AND NON-STEROIDAL ANTI-INFLAMATORY DRUGS' appear on this claim (including Paracetamol on line 778). Clinical rationale should be verified."
}
```

**Contains:**
- Drug class: ANALGESIC, ANTIPYRETICS AND NON-STEROIDAL ANTI-INFLAMATORY DRUGS
- Drug name: Paracetamol
- Line number: 778
- Recommendation: verify clinical rationale

---

## Vetting Status Logic

### PASS ✅
- **All checks passed**
- No issues found
- Claim can be approved automatically

**Example:**
```json
{
  "vetting_status": "PASS",
  "checks": [
    {"check_name": "price_comparison", "status": "PASS"},
    {"check_name": "eligibility_check", "status": "PASS"},
    {"check_name": "drug_flag_check", "status": "PASS"}
  ]
}
```

### QUERY ⚠️
- **At least one QUERY result**
- No FAIL results
- Requires manual review

**Example:**
```json
{
  "vetting_status": "QUERY",
  "checks": [
    {"check_name": "price_comparison", "status": "PASS"},
    {"check_name": "price_comparison", "status": "QUERY", "reason": "No approved tariff found..."},
    {"check_name": "eligibility_check", "status": "PASS"}
  ]
}
```

### REJECT ❌
- **At least one FAIL result**
- Critical issues found
- Claim should be rejected or returned for correction

**Example:**
```json
{
  "vetting_status": "REJECT",
  "checks": [
    {"check_name": "price_comparison", "status": "FAIL", "reason": "The submitted price of ₦2,800.00...exceeds...by 300.0%"},
    {"check_name": "eligibility_check", "status": "PASS"}
  ]
}
```

---

## AI Recommendation Structure

When `include_ai_recommendation: true`:

```json
{
  "ai_recommendation": {
    // High-level summary
    "narrative": "2 critical issues identified. Claim requires rejection or significant adjustment.",
    
    // Overall decision (PASS, QUERY, REJECT)
    "overall_recommendation": "REJECT",
    
    // Confidence level (HIGH, MEDIUM, LOW)
    "confidence": "MEDIUM",
    
    // Top issues to address
    "key_concerns": [
      "Line 767: Submitted price 2800.00 exceeds tariff 700.00 by 300.0%",
      "Line 768: Submitted price 3000.00 exceeds tariff 1000.00 by 200.0%",
      "Line 774: No tariff found for 3165"
    ],
    
    // AI model used
    "generated_by": "aws_bedrock_claude_sonnet_4_5"
  }
}
```

**Note:** If AWS Bedrock is not configured, a rule-based fallback is used:

```json
{
  "ai_recommendation": {
    "narrative": "2 critical issues identified. Claim requires rejection or significant adjustment.",
    "overall_recommendation": "REJECT",
    "confidence": "MEDIUM",
    "key_concerns": [...],
    "generated_by": "rule-based fallback (Unable to locate credentials)"
  }
}
```

---

## Supporting Fields

### submitted_value / recommended_value
- Shows what was submitted vs. what should be approved
- Used in price checks primarily
- `null` when not applicable

### variance
- Percentage difference between submitted and recommended
- Positive = overcharge, Negative = undercharge
- `null` when no tariff found

### remark_code / remark_text
- Machine-readable code (e.g., `PRICE_EXCEEDS_TARIFF`)
- Short human-readable text
- Useful for automated processing

### details
- Additional context specific to check type
- Includes line_id, service_code, drug_code, effective_date, etc.
- JSON object with variable fields

---

## Real-World Examples

### Example 1: Clean Claim (PASS)

**Claim:** 5370869241 - OLUWAFUNMILAYO ALEBIOWU

```json
{
  "vetting_status": "PASS",
  "checks": [
    {
      "check_name": "price_comparison",
      "status": "PASS",
      "reason": "The submitted price of ₦1,500.00 for service 1619 on line 760 is within acceptable range of the approved tariff (₦1,500.00)."
    },
    {
      "check_name": "eligibility_check",
      "status": "PASS",
      "reason": "Enrollee 304771 is active and fully covered under Unknown for services rendered on 2024-03-04 14:25:52."
    },
    {
      "check_name": "drug_flag_check",
      "status": "PASS",
      "reason": "No restricted or high-risk drugs were identified in this claim. All medications are approved for standard processing."
    }
  ],
  "claim_summary": {
    "total_submitted_amount": 2000.0,
    "total_recommended_amount": 2000.0
  }
}
```

**Result:** ✅ Approve (no issues found)

### Example 2: Missing Data (QUERY)

**Claim:** 5761923048 - MAYOWA OGUNWALE

```json
{
  "vetting_status": "QUERY",
  "checks": [
    {
      "check_name": "price_comparison",
      "status": "QUERY",
      "reason": "No approved tariff found for service 3404 on line 762, submitted at ₦4,950.00. Manual review required."
    },
    {
      "check_name": "eligibility_check",
      "status": "PASS",
      "reason": "Enrollee 134041 is active and fully covered under Unknown for services rendered on 2024-03-05 13:39:26."
    }
  ],
  "claim_summary": {
    "total_submitted_amount": 6210.0,
    "total_recommended_amount": 0.0
  }
}
```

**Result:** ⚠️ Manual Review (missing tariff data)

### Example 3: Overcharge Detected (REJECT)

**Claim:** 3714920568 - Olajumoke Osungade

```json
{
  "vetting_status": "REJECT",
  "checks": [
    {
      "check_name": "price_comparison",
      "status": "FAIL",
      "reason": "The submitted price of ₦2,800.00 for service 1545 on line 767 exceeds the approved tariff of ₦700.00 by 300.0%, resulting in an overcharge of ₦2,100.00 per unit.",
      "submitted_value": 2800.0,
      "recommended_value": 700.0,
      "variance": 300.0
    },
    {
      "check_name": "price_comparison",
      "status": "FAIL",
      "reason": "The submitted price of ₦3,000.00 for service 1544 on line 768 exceeds the approved tariff of ₦1,000.00 by 200.0%, resulting in an overcharge of ₦2,000.00 per unit.",
      "submitted_value": 3000.0,
      "recommended_value": 1000.0,
      "variance": 200.0
    }
  ],
  "claim_summary": {
    "total_submitted_amount": 102080.0,
    "total_recommended_amount": 90700.0
  },
  "ai_recommendation": {
    "narrative": "2 critical issues identified. Claim requires rejection or significant adjustment.",
    "overall_recommendation": "REJECT",
    "key_concerns": [
      "Line 767: Submitted price 2800.00 exceeds tariff 700.00 by 300.0%",
      "Line 768: Submitted price 3000.00 exceeds tariff 1000.00 by 200.0%"
    ]
  }
}
```

**Result:** ❌ Reject (₦11,380 overcharge detected)

---

## Integration Guidelines

### 1. Display the Reason Field Prominently

The `reason` field is the most important for users:
```javascript
checks.forEach(check => {
  console.log(`${check.check_name}: ${check.status}`);
  console.log(`Reason: ${check.reason}`);
});
```

### 2. Color-Code by Status

- `PASS` → Green ✅
- `QUERY` → Yellow/Orange ⚠️
- `FAIL` → Red ❌

### 3. Show Overall Savings

```javascript
const savings = claim_summary.total_submitted_amount - claim_summary.total_recommended_amount;
console.log(`Potential savings: ₦${savings.toFixed(2)}`);
```

### 4. Highlight Failed Checks

```javascript
const failures = checks.filter(c => c.status === "FAIL");
if (failures.length > 0) {
  console.log("Critical Issues:");
  failures.forEach(f => console.log(`- ${f.reason}`));
}
```

### 5. Use AI Recommendation (if available)

```javascript
if (ai_recommendation) {
  console.log(`AI Recommendation: ${ai_recommendation.overall_recommendation}`);
  console.log(`Confidence: ${ai_recommendation.confidence}`);
  console.log(`Summary: ${ai_recommendation.narrative}`);
}
```

---

## Performance Metrics

**Average Response Times:**
- Simple claim (2-3 items): 350-450ms
- Complex claim (10+ items): 400-500ms
- With AI recommendation: +1-2 seconds

**Response Size:**
- Typical claim: 5-15 KB
- Large claim (20+ items): 20-40 KB

---

## API Endpoint

**POST** `/api/v1/vetting/claim`

**Headers:**
```
X-API-Key: your-api-key
Content-Type: application/json
```

**Request Body:**
```json
{
  "claim_id": "5370869241",
  "options": {
    "include_ai_recommendation": false,
    "checks": ["eligibility", "price", "dosage", "drug_flags"]
  }
}
```

**Response:** Full vetting response with reasons (see structure above)

---

## Summary

✅ **Every check includes a human-readable "reason" field**  
✅ **Reasons are full sentences with interpolated values**  
✅ **Status levels: PASS, QUERY, FAIL**  
✅ **Overall vetting status: PASS, QUERY, REJECT**  
✅ **Optional AI recommendation with key concerns**  
✅ **Fast response times (350-500ms)**  
✅ **Production-ready and tested with real claims**

---

**For more information:**
- API Documentation: `/opt/hiva/README_VETTING.md`
- Live Test Report: `/opt/hiva/VETTING_LIVE_TEST_REPORT.md`
- Production Status: `/opt/hiva/VETTING_PRODUCTION_READY.md`
