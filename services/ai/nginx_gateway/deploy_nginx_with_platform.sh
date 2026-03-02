#!/bin/bash
# ============================================================================
# Deploy NGINX Configuration for api.hiva.chat
# Includes Chatbot Platform (port 8400), DCAL AI Engine (port 8300), and Main RAG (port 8000)
# ============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="$SCRIPT_DIR/api_hiva_chat_with_platform.conf"
NGINX_SITES_AVAILABLE="/etc/nginx/sites-available"
NGINX_SITES_ENABLED="/etc/nginx/sites-enabled"
BACKUP_DIR="$SCRIPT_DIR/backups/$(date +%Y%m%d_%H%M%S)"

echo "============================================================================"
echo "NGINX Configuration Deployment - Chatbot Platform SSL Fix"
echo "============================================================================"
echo ""

# Check if running as root
if [[ $EUID -ne 0 ]]; then
    echo "⚠️  Warning: This script should be run as root for NGINX configuration changes"
    echo "   Current user: $(whoami)"
    echo ""
    read -p "Continue anyway? (y/N): " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        echo "Aborted."
        exit 1
    fi
fi

# Check if new config file exists
if [[ ! -f "$CONFIG_FILE" ]]; then
    echo "❌ Configuration file not found: $CONFIG_FILE"
    exit 1
fi

# Validate new configuration
echo "🔍 Validating new NGINX configuration..."
if command -v nginx &> /dev/null; then
    nginx -t -c "$CONFIG_FILE" 2>/dev/null || {
        echo "⚠️  Standalone validation failed, will try with include paths"
    }
fi

# Create backup directory
mkdir -p "$BACKUP_DIR"

echo ""
echo "📋 Configuration Summary:"
echo "   Source: $CONFIG_FILE"
echo "   Target: $NGINX_SITES_AVAILABLE/api.hiva.chat.conf"
echo "   Backup: $BACKUP_DIR"
echo ""
echo "🔌 Services configured:"
echo "   - Chatbot Platform (port 8400) ← NEW"
echo "     • /api/v1/chat/* - Public chat endpoints"
echo "     • /api/v1/widget/* - Widget embed endpoints"
echo "     • /api/v1/chatbots/* - Org admin endpoints"
echo "     • /api/v1/organizations/* - Platform admin"
echo "     • /api/v1/analytics/* - Analytics endpoints"
echo "     • /api/v1/health - Health check"
echo ""
echo "   - DCAL AI Engine (port 8300)"
echo "     • /api/queues/* - Queue management"
echo ""
echo "   - Main RAG Service (port 8000)"
echo "     • /api/v1/providers/* - Provider RAG"
echo "     • /api/v1/clinical-pph/* - Clinical PPH"
echo ""

# Backup existing configuration
if [[ -f "$NGINX_SITES_AVAILABLE/api.hiva.chat.conf" ]]; then
    echo "💾 Backing up existing configuration..."
    cp "$NGINX_SITES_AVAILABLE/api.hiva.chat.conf" "$BACKUP_DIR/"
    echo "   ✓ Backed up to: $BACKUP_DIR/api.hiva.chat.conf"
fi

# Copy new configuration
echo ""
echo "📝 Installing new configuration..."
mkdir -p "$NGINX_SITES_AVAILABLE"
cp "$CONFIG_FILE" "$NGINX_SITES_AVAILABLE/api.hiva.chat.conf"
echo "   ✓ Installed to: $NGINX_SITES_AVAILABLE/api.hiva.chat.conf"

# Enable the site
mkdir -p "$NGINX_SITES_ENABLED"
if [[ -L "$NGINX_SITES_ENABLED/api.hiva.chat.conf" ]]; then
    rm -f "$NGINX_SITES_ENABLED/api.hiva.chat.conf"
fi
ln -sf "$NGINX_SITES_AVAILABLE/api.hiva.chat.conf" "$NGINX_SITES_ENABLED/api.hiva.chat.conf"
echo "   ✓ Enabled site: api.hiva.chat.conf"

# Validate NGINX configuration
echo ""
echo "🔍 Validating NGINX configuration..."
if nginx -t; then
    echo "   ✓ Configuration is valid"
else
    echo "   ❌ Configuration validation failed!"
    echo ""
    echo "🔄 Restoring backup..."
    if [[ -f "$BACKUP_DIR/api.hiva.chat.conf" ]]; then
        cp "$BACKUP_DIR/api.hiva.chat.conf" "$NGINX_SITES_AVAILABLE/api.hiva.chat.conf"
        echo "   ✓ Backup restored"
    fi
    exit 1
fi

# Test connectivity to services
echo ""
echo "🧪 Testing connectivity to backend services..."

# Test Chatbot Platform (port 8400)
if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8400/api/v1/health | grep -q "200"; then
    echo "   ✓ Chatbot Platform (port 8400) - RESPONDING"
else
    echo "   ⚠️ Chatbot Platform (port 8400) - NOT RESPONDING"
    echo "     (Service may need to be started)"
fi

# Test DCAL AI Engine (port 8300)
if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8300/health 2>/dev/null | grep -q "200"; then
    echo "   ✓ DCAL AI Engine (port 8300) - RESPONDING"
else
    echo "   ⚠️ DCAL AI Engine (port 8300) - NOT RESPONDING"
fi

# Test Main RAG Service (port 8000)
if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8000/health 2>/dev/null | grep -q "200"; then
    echo "   ✓ Main RAG Service (port 8000) - RESPONDING"
else
    echo "   ⚠️ Main RAG Service (port 8000) - NOT RESPONDING"
fi

echo ""
echo "============================================================================"
echo "📋 Deployment Instructions:"
echo "============================================================================"
echo ""
echo "1. Test the configuration (dry-run):"
echo "   sudo nginx -t"
echo ""
echo "2. Reload NGINX to apply changes:"
echo "   sudo systemctl reload nginx"
echo "   OR"
echo "   sudo nginx -s reload"
echo ""
echo "3. Test the chatbot endpoints:"
echo "   curl -X POST https://api.hiva.chat/api/v1/chat/ohis-assistant \\"
echo "     -H 'Content-Type: application/json' \\"
echo "     -d '{\"message\": \"Hello\"}'"
echo ""
echo "   curl https://api.hiva.chat/api/v1/health"
echo ""
echo "4. Verify SSL works:"
echo "   curl -I https://api.hiva.chat/api/v1/health"
echo ""
echo "🔄 Rollback (if needed):"
echo "   cp $BACKUP_DIR/api.hiva.chat.conf $NGINX_SITES_AVAILABLE/"
echo "   sudo nginx -s reload"
echo ""
echo "============================================================================"
echo "✅ Configuration deployed successfully!"
echo "============================================================================"
echo ""
read -p "Reload NGINX now? (y/N): " -n 1 -r
echo
if [[ $REPLY =~ ^[Yy]$ ]]; then
    if systemctl reload nginx 2>/dev/null || nginx -s reload 2>/dev/null; then
        echo "   ✓ NGINX reloaded successfully"
        echo ""
        echo "🧪 Testing endpoints via HTTPS..."
        sleep 2
        curl -s -o /dev/null -w "%{http_code}" https://api.hiva.chat/api/v1/health 2>/dev/null | grep -q "200" && \
            echo "   ✓ Health endpoint: OK" || echo "   ⚠️ Health endpoint: Check manually"
    else
        echo "   ❌ Failed to reload NGINX"
        echo "   Please reload manually: sudo systemctl reload nginx"
    fi
else
    echo ""
    echo "⚠️  NGINX NOT reloaded. Remember to reload manually:"
    echo "   sudo systemctl reload nginx"
fi

echo ""
echo "📝 Backup location: $BACKUP_DIR"
