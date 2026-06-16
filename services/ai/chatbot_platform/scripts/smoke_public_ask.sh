#!/usr/bin/env bash
# Smoke test for the public ask gateway (/api/public/ask/*).
#
# Usage:
#   BASE=http://localhost:8400 TENANT=zamfara-health ./scripts/smoke_public_ask.sh
#
# Prereqs:
#   - Port 8400 running
#   - At least one Organization with is_public_facing=true AND ≥1 ACTIVE Chatbot
#     (pass its slug in $TENANT to exercise scoped mode)
set -u

BASE=${BASE:-http://localhost:8400}
TENANT=${TENANT:-}

banner() { printf '\n\033[1;34m== %s ==\033[0m\n' "$*"; }

banner "1. Health"
curl -sS "$BASE/api/public/ask/health" | jq .

banner "2. Tenants list (+ Cache-Control header)"
curl -sS -D /tmp/pub_tenants_hdrs "$BASE/api/public/ask/tenants" | jq .
grep -i '^cache-control' /tmp/pub_tenants_hdrs || echo "WARN: Cache-Control header missing"

banner "3. General-mode query (no tenant_code)"
RESP1=$(curl -sS -X POST "$BASE/api/public/ask/query" \
  -H 'Content-Type: application/json' \
  -d '{"query":"What is HIVA and who builds it?"}')
echo "$RESP1" | jq .
SID=$(echo "$RESP1" | jq -r .session_id)

banner "4. General-mode follow-up (session continuity)"
curl -sS -X POST "$BASE/api/public/ask/query" \
  -H 'Content-Type: application/json' \
  -d "{\"query\":\"Which states does it support?\",\"session_id\":\"$SID\"}" | jq .

banner "5. Clinical deflection (must NOT call LLM)"
curl -sS -X POST "$BASE/api/public/ask/query" \
  -H 'Content-Type: application/json' \
  -d '{"query":"my patient presents with temp 39.5 BP 90/60 pulse 120 what do I do"}' | jq .

if [ -n "$TENANT" ]; then
  banner "6. Scoped-mode query (tenant=$TENANT)"
  curl -sS -X POST "$BASE/api/public/ask/query" \
    -H 'Content-Type: application/json' \
    -d "{\"query\":\"How do I enrol?\",\"tenant_code\":\"$TENANT\"}" | jq .

  banner "7. Unknown / non-public tenant (expect 404)"
  curl -sS -o /dev/stderr -w "\nHTTP %{http_code}\n" -X POST "$BASE/api/public/ask/query" \
    -H 'Content-Type: application/json' \
    -d '{"query":"anything","tenant_code":"definitely-not-a-real-tenant"}'
else
  banner "6-7. SKIPPED scoped tests (set TENANT=<public-org-slug> to enable)"
fi

banner "8. Rate-limit trip (21 quick requests — expect some 429s near the end)"
for i in $(seq 1 21); do
  code=$(curl -sS -o /dev/null -w "%{http_code}" -X POST "$BASE/api/public/ask/query" \
    -H 'Content-Type: application/json' -d '{"query":"hi"}')
  printf "%2d → %s\n" "$i" "$code"
done

banner "Smoke complete."
