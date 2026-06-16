#!/bin/bash
# =============================================================================
# Local Test Deployment Script
# =============================================================================

set -e

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

echo -e "${BLUE}==========================================${NC}"
echo -e "${BLUE}HIVA Docs Instance - Local Test Deployment${NC}"
echo -e "${BLUE}==========================================${NC}"
echo ""

# Build and start containers
echo -e "${BLUE}Building and starting test containers...${NC}"
docker-compose -f docker-compose.test.yml build
docker-compose -f docker-compose.test.yml up -d

# Wait for services to be ready
echo -e "${BLUE}Waiting for services to start...${NC}"
sleep 5

# Function to test endpoint
test_endpoint() {
    local name=$1
    local url=$2
    local expected=$3
    
    echo -n "Testing $name: "
    local status
    status=$(curl -s -o /dev/null -w "%{http_code}" "$url" 2>/dev/null || echo "000")
    
    if [ "$status" = "$expected" ]; then
        echo -e "${GREEN}✓ PASS${NC} (HTTP $status)"
        return 0
    else
        echo -e "${RED}✗ FAIL${NC} (expected $expected, got $status)"
        return 1
    fi
}

echo ""
echo -e "${BLUE}==========================================${NC}"
echo -e "${BLUE}Testing Documentation Instance (:8002)${NC}"
echo -e "${BLUE}==========================================${NC}"

# Tests for docs instance (should have docs)
test_endpoint "Swagger UI" "http://127.0.0.1:8002/docs" "200"
test_endpoint "ReDoc" "http://127.0.0.1:8002/redoc" "200"
test_endpoint "OpenAPI JSON" "http://127.0.0.1:8002/openapi.json" "200"
test_endpoint "API Health" "http://127.0.0.1:8002/api/v1/health" "200"
test_endpoint "Root Endpoint" "http://127.0.0.1:8002/" "200"

echo ""
echo -e "${BLUE}==========================================${NC}"
echo -e "${BLUE}Testing Production Instance (:8001)${NC}"
echo -e "${BLUE}==========================================${NC}"

# Tests for production instance (should NOT have docs)
test_endpoint "Swagger UI (should 404)" "http://127.0.0.1:8001/docs" "404"
test_endpoint "ReDoc (should 404)" "http://127.0.0.1:8001/redoc" "404"
test_endpoint "OpenAPI JSON (should 404)" "http://127.0.0.1:8001/openapi.json" "404"
test_endpoint "API Health" "http://127.0.0.1:8001/api/v1/health" "200"
test_endpoint "Root Endpoint" "http://127.0.0.1:8001/" "200"

echo ""
echo -e "${BLUE}==========================================${NC}"
echo -e "${BLUE}Content Verification${NC}"
echo -e "${BLUE}==========================================${NC}"

# Check that docs instance has correct environment
echo -n "Docs instance has docs_enabled=true: "
if curl -s http://127.0.0.1:8002/ | grep -q '"docs_enabled": true'; then
    echo -e "${GREEN}✓ PASS${NC}"
else
    echo -e "${RED}✗ FAIL${NC}"
fi

# Check that production has docs_enabled=false
echo -n "Production has docs_enabled=false: "
if curl -s http://127.0.0.1:8001/ | grep -q '"docs_enabled": false'; then
    echo -e "${GREEN}✓ PASS${NC}"
else
    echo -e "${RED}✗ FAIL${NC}"
fi

# Check OpenAPI title
echo -n "OpenAPI title is correct: "
TITLE=$(curl -s http://127.0.0.1:8002/openapi.json | python3 -c "import sys,json; print(json.load(sys.stdin).get('info', {}).get('title', ''))" 2>/dev/null || echo "")
if [ "$TITLE" = "HIVA Engine API" ]; then
    echo -e "${GREEN}✓ PASS${NC} ($TITLE)"
else
    echo -e "${RED}✗ FAIL${NC} (got: $TITLE)"
fi

echo ""
echo -e "${BLUE}==========================================${NC}"
echo -e "${BLUE}Test Complete${NC}"
echo -e "${BLUE}==========================================${NC}"
echo ""
echo -e "To view logs: docker-compose -f docker-compose.test.yml logs -f"
echo -e "To stop: docker-compose -f docker-compose.test.yml down"
echo ""
