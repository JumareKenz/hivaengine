#!/bin/bash
# Quick test of Resend email delivery

set -e

GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo -e "${BLUE}   Resend Email Test (Quick Verification)${NC}"
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo ""

# Check if .env has Resend configured
if ! grep -q "RESEND_API_KEY=re_" /opt/hiva/services/ai/admin_chat/.env; then
    echo -e "${RED}Error: RESEND_API_KEY not configured in .env${NC}"
    echo "Run: /opt/hiva/scripts/configure_resend.sh"
    exit 1
fi

API_KEY=$(grep "RESEND_API_KEY=" /opt/hiva/services/ai/admin_chat/.env | cut -d'=' -f2)
FROM_EMAIL=$(grep "EMAIL_FROM_ADDRESS=" /opt/hiva/services/ai/admin_chat/.env | cut -d'=' -f2 || echo "reports@hiva.chat")

echo -e "${GREEN}✓ Resend configured${NC}"
echo "  API Key: ${API_KEY:0:15}..."
echo "  From: $FROM_EMAIL"
echo ""

# Simple test email via Resend API directly
echo -e "${BLUE}Sending test email...${NC}"
echo ""

read -p "Enter recipient email address: " RECIPIENT

RESPONSE=$(curl -s -X POST https://api.resend.com/emails \
    -H "Authorization: Bearer $API_KEY" \
    -H "Content-Type: application/json" \
    -d "{
        \"from\": \"HIVA Reports <$FROM_EMAIL>\",
        \"to\": [\"$RECIPIENT\"],
        \"subject\": \"HIVA Email Service Test\",
        \"html\": \"<div style='font-family: sans-serif; padding: 20px;'><h2 style='color: #1a472a;'>✅ HIVA Email Service is Working!</h2><p>Your Resend integration is configured correctly.</p><p>This test email confirms that automated DHIS2 reports will be delivered successfully.</p><hr style='margin: 20px 0;'/><p style='color: #666; font-size: 12px;'>Sent from HIVA Report Scheduler</p></div>\"
    }")

echo -e "${YELLOW}Response from Resend:${NC}"
echo "$RESPONSE" | jq . 2>/dev/null || echo "$RESPONSE"
echo ""

# Check if successful
if echo "$RESPONSE" | jq -e '.id' > /dev/null 2>&1; then
    EMAIL_ID=$(echo "$RESPONSE" | jq -r '.id')
    echo -e "${GREEN}✅ Email sent successfully!${NC}"
    echo "  Email ID: $EMAIL_ID"
    echo "  Recipient: $RECIPIENT"
    echo ""
    echo -e "${BLUE}Track delivery:${NC} https://resend.com/emails/$EMAIL_ID"
    echo ""
    echo -e "${GREEN}Next step:${NC} Test full report generation with:"
    echo "  /opt/hiva/scripts/test_report_email.sh <jwt-token> $RECIPIENT"
else
    echo -e "${RED}❌ Email failed to send${NC}"
    echo ""
    ERROR=$(echo "$RESPONSE" | jq -r '.message // .error // "Unknown error"')
    echo -e "${RED}Error:${NC} $ERROR"
    echo ""
    echo -e "${YELLOW}Common issues:${NC}"
    echo "  - Invalid API key"
    echo "  - 'From' email domain not verified in Resend"
    echo "  - For testing, use: onboarding@resend.dev"
    echo ""
    echo "Check Resend dashboard: https://resend.com"
fi

echo ""
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
