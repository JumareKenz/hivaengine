#!/bin/bash
# Test DHIS2 report generation and email delivery

set -e

# Colors
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo -e "${BLUE}   HIVA Report Email Test Script${NC}"
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo ""

# Check if JWT token is provided
if [ -z "$1" ]; then
    echo -e "${RED}Error: JWT token required${NC}"
    echo "Usage: $0 <jwt-token> [email@example.com]"
    echo ""
    echo "To get a token:"
    echo "1. Go to https://portal.hiva.chat and log in"
    echo "2. Open browser DevTools > Network tab"
    echo "3. Look for Authorization header in API requests"
    exit 1
fi

TOKEN="$1"
RECIPIENT="${2:-admin@example.com}"

echo -e "${YELLOW}Configuration:${NC}"
echo "  API: https://ai.hiva.chat"
echo "  Recipient: $RECIPIENT"
echo ""

# Get connection ID from user's connections
echo -e "${BLUE}Step 1: Fetching DHIS2 connections...${NC}"
CONNECTIONS=$(curl -s -X GET "https://ai.hiva.chat/api/v1/portal/connections" \
    -H "Authorization: Bearer $TOKEN")

CONNECTION_ID=$(echo "$CONNECTIONS" | jq -r '.[0].id // empty')

if [ -z "$CONNECTION_ID" ]; then
    echo -e "${RED}No DHIS2 connections found. Please add a connection first.${NC}"
    exit 1
fi

CONNECTION_NAME=$(echo "$CONNECTIONS" | jq -r '.[0].name // "Unknown"')
echo -e "${GREEN}✓ Found connection: $CONNECTION_NAME ($CONNECTION_ID)${NC}"
echo ""

# Generate test report with email
echo -e "${BLUE}Step 2: Generating test report...${NC}"
echo "  This will:"
echo "    1. Fetch DHIS2 analytics data"
echo "    2. Generate LLM narrative"
echo "    3. Create PDF report"
echo "    4. Send email to: $RECIPIENT"
echo ""

RESPONSE=$(curl -s -X POST "https://ai.hiva.chat/api/v1/portal/reports/test" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "{
        \"connection_id\": \"$CONNECTION_ID\",
        \"org_units\": [\"MkrYwuQL001\"],
        \"periods\": [\"2025Q1\", \"2025Q2\"],
        \"indicators\": [\"DD480KjzWyI\"],
        \"data_elements\": [],
        \"output_format\": \"pdf\",
        \"send_email\": true,
        \"email_recipients\": [\"$RECIPIENT\"]
    }")

SUCCESS=$(echo "$RESPONSE" | jq -r '.success // false')
MESSAGE=$(echo "$RESPONSE" | jq -r '.message // "Unknown error"')
EMAIL_SENT=$(echo "$RESPONSE" | jq -r '.email_sent // false')
FILE_URL=$(echo "$RESPONSE" | jq -r '.file_url // ""')
ERROR=$(echo "$RESPONSE" | jq -r '.error // ""')

echo ""
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo -e "${BLUE}   Test Results${NC}"
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo ""

if [ "$SUCCESS" = "true" ]; then
    echo -e "${GREEN}✓ Report generation: SUCCESS${NC}"
    echo -e "  $MESSAGE"
    echo ""

    if [ "$EMAIL_SENT" = "true" ]; then
        echo -e "${GREEN}✓ Email delivery: SUCCESS${NC}"
        echo -e "  Email sent to: $RECIPIENT"
        echo ""
        echo -e "${YELLOW}Check your inbox (and spam folder!)${NC}"
    else
        echo -e "${YELLOW}⚠ Email delivery: NOT CONFIGURED${NC}"
        echo "  Email service is not configured."
        echo "  Add SMTP credentials to .env file:"
        echo ""
        echo "    SMTP_HOST=smtp.gmail.com"
        echo "    SMTP_PORT=587"
        echo "    SMTP_USER=your-email@gmail.com"
        echo "    SMTP_PASSWORD=your-app-password"
        echo ""
        echo "  Then restart: sudo systemctl restart hiva-admin-chat"
    fi

    if [ -n "$FILE_URL" ]; then
        echo ""
        echo -e "${GREEN}✓ Report file saved${NC}"
        echo "  Download: https://ai.hiva.chat$FILE_URL"
        echo ""
        echo "  Local path:"
        FILENAME=$(basename "$FILE_URL")
        echo "  /opt/hiva/output/reports/$FILENAME"

        if [ -f "/opt/hiva/output/reports/$FILENAME" ]; then
            SIZE=$(ls -lh "/opt/hiva/output/reports/$FILENAME" | awk '{print $5}')
            echo "  File size: $SIZE"
        fi
    fi
else
    echo -e "${RED}✗ Report generation: FAILED${NC}"
    echo "  $MESSAGE"

    if [ -n "$ERROR" ]; then
        echo ""
        echo -e "${RED}Error details:${NC}"
        echo "  $ERROR"
    fi

    echo ""
    echo -e "${YELLOW}Troubleshooting:${NC}"
    echo "  1. Check service logs: sudo journalctl -u hiva-admin-chat -n 50"
    echo "  2. Verify DHIS2 connection is working"
    echo "  3. Ensure indicators/org units are valid"
fi

echo ""
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
