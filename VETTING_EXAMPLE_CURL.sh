#!/bin/bash
#
# Example curl request for HIVA AI Vetting Service
# POST /api/v1/vetting/claim
#
# Prerequisites:
# 1. Service running on localhost:8400
# 2. Valid API key (replace API_KEY below)
# 3. Claim exists in organization database
#

API_KEY="cp_your_api_key_here"
BASE_URL="http://localhost:8400/api/v1"

echo "╔═══════════════════════════════════════════════════════╗"
echo "║  HIVA AI Vetting Service — Example Request           ║"
echo "╚═══════════════════════════════════════════════════════╝"
echo ""

# Check health endpoint first
echo "→ Checking service health..."
curl -s "${BASE_URL}/vetting/health" | jq .
echo ""

# Submit vetting request
echo "→ Submitting claim for AI vetting..."
curl -X POST "${BASE_URL}/vetting/claim" \
  -H "X-API-Key: ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "claim_id": "CLM-2026-12345",
    "options": {
      "include_ai_recommendation": true,
      "checks": ["price", "dosage", "eligibility", "drug_flags"]
    }
  }' | jq .

echo ""
echo "✓ Request complete"
echo ""
echo "Response fields:"
echo "  - vetting_status: Overall result (PASS/QUERY/REJECT)"
echo "  - checks: Array of individual check results"
echo "  - claim_summary: High-level claim data"
echo "  - ai_recommendation: AI-generated narrative and recommendation"
echo "  - metadata: Request tracking info (vetting_id, duration_ms)"
echo ""
