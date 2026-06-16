#!/bin/bash
# Interactive SMTP configuration helper for HIVA report emails

set -e

# Colors
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

ENV_FILE="/opt/hiva/services/ai/admin_chat/.env"

echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo -e "${BLUE}   HIVA SMTP Configuration${NC}"
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo ""

if [ ! -f "$ENV_FILE" ]; then
    echo -e "${RED}Error: .env file not found at $ENV_FILE${NC}"
    exit 1
fi

echo -e "${YELLOW}Choose your email provider:${NC}"
echo "  1) Gmail"
echo "  2) Outlook/Office365"
echo "  3) Custom SMTP"
echo ""
read -p "Enter choice [1-3]: " PROVIDER_CHOICE

case $PROVIDER_CHOICE in
    1)
        SMTP_HOST="smtp.gmail.com"
        SMTP_PORT="587"
        echo ""
        echo -e "${BLUE}Gmail Configuration${NC}"
        echo ""
        echo -e "${YELLOW}Important: You need a Gmail App Password, not your regular password.${NC}"
        echo ""
        echo "Steps to get an App Password:"
        echo "  1. Go to https://myaccount.google.com/apppasswords"
        echo "  2. Sign in to your Gmail account"
        echo "  3. Select 'Mail' as the app"
        echo "  4. Generate password (16-character code)"
        echo "  5. Copy that password for the next step"
        echo ""
        read -p "Press Enter when ready to continue..."
        echo ""
        ;;
    2)
        SMTP_HOST="smtp.office365.com"
        SMTP_PORT="587"
        echo ""
        echo -e "${BLUE}Outlook/Office365 Configuration${NC}"
        echo ""
        ;;
    3)
        echo ""
        read -p "Enter SMTP host: " SMTP_HOST
        read -p "Enter SMTP port [587]: " SMTP_PORT
        SMTP_PORT="${SMTP_PORT:-587}"
        ;;
    *)
        echo -e "${RED}Invalid choice${NC}"
        exit 1
        ;;
esac

echo ""
read -p "Enter your email address: " SMTP_USER
read -sp "Enter your password/app password: " SMTP_PASSWORD
echo ""
echo ""
read -p "Enter 'From' address [$SMTP_USER]: " EMAIL_FROM
EMAIL_FROM="${EMAIL_FROM:-$SMTP_USER}"
read -p "Enter 'From' name [HIVA Reports]: " FROM_NAME
FROM_NAME="${FROM_NAME:-HIVA Reports}"

echo ""
echo -e "${YELLOW}Summary:${NC}"
echo "  SMTP Host: $SMTP_HOST"
echo "  SMTP Port: $SMTP_PORT"
echo "  SMTP User: $SMTP_USER"
echo "  From Address: $EMAIL_FROM"
echo "  From Name: $FROM_NAME"
echo ""
read -p "Save these settings? [y/N]: " CONFIRM

if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
    echo "Cancelled."
    exit 0
fi

echo ""
echo -e "${BLUE}Updating .env file...${NC}"

# Remove existing SMTP config if present
sed -i '/^SMTP_HOST=/d' "$ENV_FILE"
sed -i '/^SMTP_PORT=/d' "$ENV_FILE"
sed -i '/^SMTP_USER=/d' "$ENV_FILE"
sed -i '/^SMTP_PASSWORD=/d' "$ENV_FILE"
sed -i '/^EMAIL_FROM_ADDRESS=/d' "$ENV_FILE"
sed -i '/^EMAIL_FROM_NAME=/d' "$ENV_FILE"

# Append new config
cat >> "$ENV_FILE" << EOF

# ── Email Service Configuration ──────────────────────────────────────────────
SMTP_HOST=$SMTP_HOST
SMTP_PORT=$SMTP_PORT
SMTP_USER=$SMTP_USER
SMTP_PASSWORD=$SMTP_PASSWORD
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
else
    echo -e "${GREEN}✓ Email service initialized successfully${NC}"
fi

echo ""
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
echo -e "${GREEN}Setup complete!${NC}"
echo ""
echo "Next steps:"
echo "  1. Test report generation:"
echo "     /opt/hiva/scripts/test_report_email.sh <jwt-token> your-email@example.com"
echo ""
echo "  2. Check logs if needed:"
echo "     sudo journalctl -u hiva-admin-chat -f | grep -i email"
echo ""
echo -e "${BLUE}════════════════════════════════════════════════════════════════${NC}"
