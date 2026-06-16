#!/bin/bash
# =============================================================================
# HIVA Engine - Documentation Instance Verification Script
# =============================================================================

set -e

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo "=========================================="
echo "HIVA Docs Instance - Verification"
echo "=========================================="
echo ""

FAILED=0

# Function to check HTTP status
check_endpoint() {
    local url=$1
    local expected=$2
    local description=$3
    
    echo -n "Testing $description: "
    
    local status
    status=$(curl -s -o /dev/null -w "%{http_code}" "$url" 2>/dev/null || echo "000")
    
    if [ "$status" = "$expected" ]; then
        echo -e "${GREEN}✓ PASS${NC} ($status)"
        return 0
    else
        echo -e "${RED}✗ FAIL${NC} (got $status, expected $expected)"
        return 1
    fi
}

# Test 1: Docs instance endpoints
echo "1. Documentation Instance (docs.hiva.chat)"
echo "------------------------------------------"

if ! check_endpoint "https://docs.hiva.chat/docs" "200" "Swagger UI"; then
    FAILED=$((FAILED + 1))
fi

if ! check_endpoint "https://docs.hiva.chat/redoc" "200" "ReDoc"; then
    FAILED=$((FAILED + 1))
fi

if ! check_endpoint "https://docs.hiva.chat/openapi.json" "200" "OpenAPI JSON"; then
    FAILED=$((FAILED + 1))
fi

if ! check_endpoint "https://docs.hiva.chat/api/v1/health" "200" "API Health"; then
    FAILED=$((FAILED + 1))
fi

echo ""

# Test 2: Production endpoints (should NOT have docs)
echo "2. Production Instance (api.hiva.chat)"
echo "--------------------------------------"

if check_endpoint "https://api.hiva.chat/docs" "404" "Swagger UI (should 404)"; then
    :  # Expected to pass (404 is correct)
else
    echo -e "${YELLOW}⚠ WARNING${NC}: Production docs endpoint returned non-404"
fi

if ! check_endpoint "https://api.hiva.chat/api/v1/health" "200" "API Health"; then
    FAILED=$((FAILED + 1))
fi

echo ""

# Test 3: Content verification
echo "3. Content Verification"
echo "----------------------"

echo -n "Checking OpenAPI title: "
TITLE=$(curl -s https://docs.hiva.chat/openapi.json | jq -r '.info.title' 2>/dev/null || echo "")
if [ "$TITLE" = "HIVA Engine API" ]; then
    echo -e "${GREEN}✓ PASS${NC} ($TITLE)"
else
    echo -e "${RED}✗ FAIL${NC} (got: $TITLE)"
    FAILED=$((FAILED + 1))
fi

echo -n "Checking API version: "
VERSION=$(curl -s https://docs.hiva.chat/openapi.json | jq -r '.info.version' 2>/dev/null || echo "")
if [ -n "$VERSION" ]; then
    echo -e "${GREEN}✓ PASS${NC} (v$VERSION)"
else
    echo -e "${RED}✗ FAIL${NC}"
    FAILED=$((FAILED + 1))
fi

echo ""

# Summary
echo "=========================================="
if [ $FAILED -eq 0 ]; then
    echo -e "${GREEN}✓ All tests passed!${NC}"
    echo "Documentation instance is working correctly."
    exit 0
else
    echo -e "${RED}✗ $FAILED test(s) failed${NC}"
    echo "Please check the deployment."
    exit 1
fi
