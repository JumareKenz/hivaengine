#!/bin/bash
#
# Restart HIVA Chatbot Platform to Load AI Vetting Service
#
# This script restarts the chatbot_platform service to load
# the newly integrated AI vetting router.
#

echo "╔═══════════════════════════════════════════════════════╗"
echo "║  HIVA AI Vetting Service — Service Restart            ║"
echo "╚═══════════════════════════════════════════════════════╝"
echo ""

# Check if running as root
if [ "$EUID" -ne 0 ]; then
   echo "⚠️  This script requires sudo privileges"
   echo "   Run: sudo bash $0"
   exit 1
fi

echo "→ Checking current service status..."
systemctl status hiva-chatbot-platform --no-pager | head -3
echo ""

echo "→ Restarting HIVA Chatbot Platform..."
systemctl restart hiva-chatbot-platform

# Wait for service to start
echo "→ Waiting for service to start..."
sleep 3

# Check status
if systemctl is-active --quiet hiva-chatbot-platform; then
    echo "✅ Service restarted successfully"
    echo ""
    systemctl status hiva-chatbot-platform --no-pager | head -5
else
    echo "❌ Service failed to start"
    echo ""
    echo "Check logs:"
    echo "  journalctl -u hiva-chatbot-platform -n 50 --no-pager"
    exit 1
fi

echo ""
echo "→ Testing vetting health endpoint..."
sleep 2

HEALTH_RESPONSE=$(curl -s http://localhost:8400/api/v1/vetting/health)

if echo "$HEALTH_RESPONSE" | grep -q "vetting"; then
    echo "✅ Vetting service health check passed"
    echo ""
    echo "$HEALTH_RESPONSE" | jq . 2>/dev/null || echo "$HEALTH_RESPONSE"
else
    echo "⚠️  Health check response:"
    echo "$HEALTH_RESPONSE"
    echo ""
    echo "Note: If you see 'Not Found', the endpoint may take a few more seconds to load."
    echo "      Wait 10 seconds and test manually:"
    echo "      curl http://localhost:8400/api/v1/vetting/health | jq"
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "✅ Service restart complete"
echo ""
echo "Next steps:"
echo "1. Test health check:"
echo "   curl http://localhost:8400/api/v1/vetting/health | jq"
echo ""
echo "2. Generate API key for Claimify (see README_VETTING.md)"
echo ""
echo "3. Test with real claim data"
echo ""
echo "View logs:"
echo "  journalctl -u hiva-chatbot-platform -f | grep vetting"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
