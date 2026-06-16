#!/usr/bin/env bash
# smoke_test_chat_wiring.sh
#
# Manually verify Chat with Data (agency chat) end-to-end wiring.
# Run on the server as the service user.
#
# Replace the two placeholder values before running:
#   JWT_TOKEN    — a valid RS256 JWT issued by Port 8400 (org-member or org-admin)
#   CONNECTION_ID — a UUID from the org_db_connections table on Port 8400

set -euo pipefail

BASE_8001="http://localhost:8001"
BASE_8400="http://localhost:8400"
INTERNAL_SECRET="VOMwEijZrgjTYP3XbiCtexGNPkAIuYUOSBEnb3HsjsQ"

JWT_TOKEN="YOUR_JWT_TOKEN"
CONNECTION_ID="YOUR_CONNECTION_ID"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

pass() { echo -e "${GREEN}PASS${NC} — $1"; }
fail() { echo -e "${RED}FAIL${NC} — $1"; exit 1; }
info() { echo -e "${YELLOW}INFO${NC} — $1"; }

# ── 1. Port 8001 health ───────────────────────────────────────────────────────
echo ""
echo "=== 1. Port 8001 health check ==="
HEALTH=$(curl -sf "$BASE_8001/health") || fail "Port 8001 not reachable"
echo "$HEALTH" | python3 -m json.tool
STATUS=$(echo "$HEALTH" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('status',''))")
[ "$STATUS" = "healthy" ] && pass "Port 8001 healthy" || fail "Port 8001 status=$STATUS"

# ── 2. Internal secret handshake — Port 8001 ─────────────────────────────────
echo ""
echo "=== 2. Internal bridge secret handshake (Port 8001) ==="
SYNCED=$(curl -sf "$BASE_8001/internal/synced-connections" \
  -H "X-Internal-Secret: $INTERNAL_SECRET") \
  || fail "Port 8001 /internal/synced-connections rejected the request"
echo "$SYNCED" | python3 -m json.tool
COUNT=$(echo "$SYNCED" | python3 -c "import sys,json; print(len(json.load(sys.stdin)))")
info "$COUNT synced connection(s) with pending crawls in Port 8001 registry"
pass "Internal secret accepted by Port 8001"

# ── 3. Port 8400 internal list ───────────────────────────────────────────────
echo ""
echo "=== 3. Port 8400 internal connections list ==="
LIST=$(curl -sf "$BASE_8400/internal/connections/list" \
  -H "X-Internal-Secret: $INTERNAL_SECRET") \
  || fail "Port 8400 /internal/connections/list rejected the request"
echo "$LIST" | python3 -m json.tool
COUNT=$(echo "$LIST" | python3 -c "import sys,json; print(len(json.load(sys.stdin)))")
info "$COUNT non-revoked connection(s) on Port 8400"
pass "Port 8400 internal list reachable"

# ── 4. Trigger resync-all ─────────────────────────────────────────────────────
echo ""
echo "=== 4. Trigger resync-all (recover missed sync events) ==="
RESYNC=$(curl -sf -X POST "$BASE_8001/internal/connections/resync-all" \
  -H "X-Internal-Secret: $INTERNAL_SECRET") \
  || fail "POST /internal/connections/resync-all failed"
echo "$RESYNC" | python3 -m json.tool
ERRORS=$(echo "$RESYNC" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('errors',[])))")
[ "$ERRORS" -eq 0 ] && pass "resync-all completed with 0 errors" \
  || fail "resync-all reported $ERRORS error(s) — check logs"

# ── 5. Chat with Data query ───────────────────────────────────────────────────
echo ""
echo "=== 5. Chat with Data query ==="
if [ "$JWT_TOKEN" = "YOUR_JWT_TOKEN" ] || [ "$CONNECTION_ID" = "YOUR_CONNECTION_ID" ]; then
  info "Skipping chat query — set JWT_TOKEN and CONNECTION_ID at the top of this script"
else
  CHAT=$(curl -sf -X POST "$BASE_8001/api/v1/agency/chat/query" \
    -H "Authorization: Bearer $JWT_TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"message\": \"How many records are in the database?\", \"connection_id\": \"$CONNECTION_ID\"}") \
    || fail "POST /api/v1/agency/chat/query failed"
  echo "$CHAT" | python3 -m json.tool
  pass "Chat with Data returned a response"
fi

echo ""
echo -e "${GREEN}=== All checks passed ===${NC}"
