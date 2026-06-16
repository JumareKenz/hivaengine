#!/bin/bash
# Configure Resend API for HIVA email reports

set -e

# Colors
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

ENV_FILE="/opt/hiva/services/ai/admin_chat/.env"

echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo -e "${BLUE}   HIVA Resend Email Configuration${NC}"
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo ""

if [ ! -f "$ENV_FILE" ]; then
    echo -e "${RED}Error: .env file not found at $ENV_FILE${NC}"
    exit 1
fi

echo -e "${GREEN}Why Resend?${NC}"
echo "  ✓ Simple API (no SMTP complexity)"
echo "  ✓ 100 emails/day free tier"
echo "  ✓ 3,000 emails/month for \$20"
echo "  ✓ Better deliverability than Gmail"
echo "  ✓ No app passwords or 2FA hassle"
echo ""

echo -e "${YELLOW}Setup Steps:${NC}"
echo "  1. Go to https://resend.com and sign up (free)"
echo "  2. Verify your domain (or use their test domain for now)"
echo "  3. Generate an API key at https://resend.com/api-keys"
echo "  4. Copy the API key (starts with 're_')"
echo ""

read -p "Press Enter when you have your API key ready..."
echo ""

read -p "Enter your Resend API key (re_...): " RESEND_API_KEY

if [[ ! "$RESEND_API_KEY" =~ ^re_ ]]; then
    echo -e "${RED}Warning: API key should start with 're_'${NC}"
    read -p "Continue anyway? [y/N]: " CONFIRM
    if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
        echo "Cancelled."
        exit 0
    fi
fi

echo ""
read -p "Enter 'From' email address [reports@hiva.chat]: " EMAIL_FROM
EMAIL_FROM="${EMAIL_FROM:-reports@hiva.chat}"

read -p "Enter 'From' name [HIVA Reports]: " FROM_NAME
FROM_NAME="${FROM_NAME:-HIVA Reports}"

echo ""
echo -e "${YELLOW}Summary:${NC}"
echo "  API Key: ${RESEND_API_KEY:0:10}... (hidden)"
echo "  From Address: $EMAIL_FROM"
echo "  From Name: $FROM_NAME"
echo ""

echo -e "${YELLOW}Note:${NC} If you're using the Resend test domain, your 'From' address"
echo "must be something like: you@resend.dev"
echo ""
echo "For production, verify your domain (hiva.chat) in Resend dashboard."
echo ""

read -p "Save these settings? [y/N]: " CONFIRM

if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
    echo "Cancelled."
    exit 0
fi

echo ""
echo -e "${BLUE}Updating .env file...${NC}"

# Remove existing email config if present
sed -i '/^RESEND_API_KEY=/d' "$ENV_FILE"
sed -i '/^SMTP_HOST=/d' "$ENV_FILE"
sed -i '/^SMTP_PORT=/d' "$ENV_FILE"
sed -i '/^SMTP_USER=/d' "$ENV_FILE"
sed -i '/^SMTP_PASSWORD=/d' "$ENV_FILE"
sed -i '/^EMAIL_FROM_ADDRESS=/d' "$ENV_FILE"
sed -i '/^EMAIL_FROM_NAME=/d' "$ENV_FILE"

# Append Resend config
cat >> "$ENV_FILE" << EOF

# ── Email Service Configuration (Resend) ─────────────────────────────────────
# Get API key from: https://resend.com/api-keys
RESEND_API_KEY=$RESEND_API_KEY
EMAIL_FROM_ADDRESS=$EMAIL_FROM
EMAIL_FROM_NAME=$FROM_NAME
EOF

echo -e "${GREEN}✓ Configuration saved to $ENV_FILE${NC}"
echo ""

# Restart service
echo -e "${BLUE}Restarting hiva-admin-chat service...${NC}"
sudo systemctl restart hiva-admin-chat

echo ""
echo -e "${GREEN}✓ Service restarted${NC}"
echo ""

# Wait for service to start
sleep 3

# Check if email service initialized
echo -e "${BLUE}Checking email service status...${NC}"
LOG_OUTPUT=$(sudo journalctl -u hiva-admin-chat -n 100 --no-pager | grep -i "email" || true)

if echo "$LOG_OUTPUT" | grep -q "Email service not configured"; then
    echo -e "${RED}✗ Email service failed to initialize${NC}"
    echo "  Check logs: sudo journalctl -u hiva-admin-chat -n 50"
elif echo "$LOG_OUTPUT" | grep -q "Resend API"; then
    echo -e "${GREEN}✓ Email service initialized with Resend API${NC}"
else
    echo -e "${YELLOW}⚠ Email service status unclear (check logs)${NC}"
fi

echo ""
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo -e "${GREEN}Setup complete!${NC}"
echo ""
echo "Next steps:"
echo "  1. Test email delivery:"
echo "     /opt/hiva/scripts/test_report_email.sh <jwt-token> your-email@example.com"
echo ""
echo "  2. If using Resend test domain, remember:"
echo "     - Can only send to verified email addresses"
echo "     - 'From' must be @resend.dev"
echo "     - Verify your domain for production use"
echo ""
echo "  3. Check Resend dashboard for delivery logs:"
echo "     https://resend.com/emails"
echo ""
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
