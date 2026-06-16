#!/bin/bash
# =============================================================================
# HIVA Engine - Docs Instance One-Line Installer & Deployer
# =============================================================================
# This script downloads, configures, and deploys the docs instance automatically
# 
# One-line install:
#   curl -fsSL https://raw.githubusercontent.com/yourorg/hiva/main/install_docs.sh | sudo bash
#
# Or with wget:
#   wget -qO- https://raw.githubusercontent.com/yourorg/hiva/main/install_docs.sh | sudo bash
# =============================================================================

set -e

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
log() { echo -e "${BLUE}[$(date +%H:%M:%S)]${NC} $1"; }
success() { echo -e "${GREEN}[✓]${NC} $1"; }
warn() { echo -e "${YELLOW}[!]${NC} $1"; }
error() { echo -e "${RED}[✗]${NC} $1"; exit 1; }

INSTALL_DIR="/opt/hiva/services/ai/docs_instance"
REPO_URL="https://raw.githubusercontent.com/jumarekenz/hiva/main/services/ai/docs_instance"

clear
echo "╔════════════════════════════════════════════════════════════════╗"
echo "║       HIVA Engine - Documentation Instance Installer           ║"
echo "╚════════════════════════════════════════════════════════════════╝"
echo ""

# Check if running as root for nginx
if [ "$EUID" -ne 0 ]; then
    warn "Not running as root. Will deploy but skip nginx config."
    warn "Run with sudo for full deployment including nginx."
    SUDO=""
else
    SUDO="sudo"
fi

# Step 1: Check prerequisites
log "Step 1/6: Checking prerequisites..."
command -v docker >/dev/null 2>&1 || error "Docker not installed. Install: curl -fsSL https://get.docker.com | sh"
command -v docker-compose >/dev/null 2>&1 || error "Docker Compose not installed"
success "Prerequisites OK"

# Step 2: Create directory and download
log "Step 2/6: Downloading documentation instance files..."
mkdir -p "$INSTALL_DIR"
cd "$INSTALL_DIR"

# Download all required files
for file in main.py docker-compose.docs.yml .env.example deploy.sh verify.sh; do
    log "  Downloading $file..."
    curl -fsSL "$REPO_URL/$file" -o "$file" 2>/dev/null || warn "Could not download $file (will create from template)"
done

# Download nginx config if root
if [ -n "$SUDO" ]; then
    mkdir -p nginx
    curl -fsSL "$REPO_URL/nginx/docs.hiva.chat.conf" -o nginx/docs.hiva.chat.conf 2>/dev/null || true
fi

success "Files downloaded to $INSTALL_DIR"

# Step 3: Configure environment
log "Step 3/6: Configuring environment..."

if [ ! -f ".env" ]; then
    if [ -f ".env.example" ]; then
        cp .env.example .env
    else
        # Create minimal .env
        cat > .env << 'EOF'
# Documentation Instance Configuration
ENABLE_API_DOCS=true
PORT=8002
HOST=0.0.0.0
API_ROOT_PATH=
UVICORN_WORKERS=2
LOG_LEVEL=info

# Database (USE READ-ONLY USER FOR SECURITY!)
PLATFORM_DB_URL=postgresql://hiva_readonly:password@localhost:5432/hiva_db

# Redis (use DB 1 to separate from production)
REDIS_URL=redis://localhost:6379/1

# External APIs
GROQ_API_KEY=your_groq_api_key_here

# CORS
ALLOWED_ORIGINS=https://docs.hiva.chat,https://hiva.chat,http://localhost:3000

# Rate Limiting (stricter for docs)
RATE_LIMIT_PER_MINUTE=60
EOF
    fi
    warn "Created .env file - PLEASE EDIT IT with your actual database and API credentials"
fi

# Ensure ENABLE_API_DOCS is true
if grep -q "ENABLE_API_DOCS=false" .env 2>/dev/null; then
    sed -i 's/ENABLE_API_DOCS=false/ENABLE_API_DOCS=true/' .env
    log "  Set ENABLE_API_DOCS=true"
fi

# Ensure PORT is 8002
if grep -q "PORT=8001" .env 2>/dev/null; then
    sed -i 's/PORT=8001/PORT=8002/' .env
    log "  Set PORT=8002"
fi

success "Environment configured"

# Step 4: Deploy with Docker
log "Step 4/6: Deploying with Docker..."
chmod +x deploy.sh verify.sh 2>/dev/null || true

# Pull and start
docker-compose -f docker-compose.docs.yml pull 2>/dev/null || true
docker-compose -f docker-compose.docs.yml up -d

# Wait for health
log "  Waiting for service to start..."
for i in {1..15}; do
    if curl -s http://127.0.0.1:8002/api/v1/health 2>/dev/null | grep -q "healthy"; then
        success "Service is healthy!"
        break
    fi
    echo -n "."
    sleep 2
done
echo ""

# Check if actually healthy
if ! curl -s http://127.0.0.1:8002/api/v1/health 2>/dev/null | grep -q "healthy"; then
    error "Service failed to start. Check logs: docker-compose -f docker-compose.docs.yml logs"
fi

# Step 5: Configure nginx (if root)
if [ -n "$SUDO" ] && [ -f "nginx/docs.hiva.chat.conf" ]; then
    log "Step 5/6: Configuring nginx..."
    
    cp nginx/docs.hiva.chat.conf /etc/nginx/sites-available/docs.hiva.chat.conf
    
    if [ ! -L /etc/nginx/sites-enabled/docs.hiva.chat.conf ]; then
        ln -sf /etc/nginx/sites-available/docs.hiva.chat.conf /etc/nginx/sites-enabled/
    fi
    
    if nginx -t 2>/dev/null; then
        systemctl reload nginx
        success "Nginx configured and reloaded"
    else
        warn "Nginx config test failed - may need manual configuration"
    fi
else
    log "Step 5/6: Skipping nginx configuration (not root or no config file)"
fi

# Step 6: Verification
log "Step 6/6: Running verification..."
echo ""

TEST_FAILED=0

echo -n "  Docs endpoint (/docs): "
if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/docs | grep -q "200"; then
    echo -e "${GREEN}✓ 200${NC}"
else
    echo -e "${RED}✗ FAIL${NC}"
    TEST_FAILED=1
fi

echo -n "  ReDoc endpoint (/redoc): "
if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/redoc | grep -q "200"; then
    echo -e "${GREEN}✓ 200${NC}"
else
    echo -e "${RED}✗ FAIL${NC}"
    TEST_FAILED=1
fi

echo -n "  OpenAPI JSON (/openapi.json): "
if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/openapi.json | grep -q "200"; then
    echo -e "${GREEN}✓ 200${NC}"
else
    echo -e "${RED}✗ FAIL${NC}"
    TEST_FAILED=1
fi

echo -n "  API health (/api/v1/health): "
if curl -s http://127.0.0.1:8002/api/v1/health 2>/dev/null | grep -q "healthy"; then
    echo -e "${GREEN}✓ OK${NC}"
else
    echo -e "${RED}✗ FAIL${NC}"
    TEST_FAILED=1
fi

# Check docs_enabled flag
echo -n "  Docs enabled flag: "
if curl -s http://127.0.0.1:8002/ 2>/dev/null | grep -q '"docs_enabled": true'; then
    echo -e "${GREEN}✓ true${NC}"
else
    echo -e "${RED}✗ FAIL${NC}"
    TEST_FAILED=1
fi

echo ""

# Print final summary
echo "╔════════════════════════════════════════════════════════════════╗"
if [ $TEST_FAILED -eq 0 ]; then
    echo -e "║              ${GREEN}✓ DEPLOYMENT SUCCESSFUL!${NC}                         ║"
else
    echo -e "║              ${YELLOW}⚠ DEPLOYMENT COMPLETED WITH WARNINGS${NC}            ║"
fi
echo "╚════════════════════════════════════════════════════════════════╝"
echo ""
echo -e "${GREEN}Documentation URLs:${NC}"
echo "  • Swagger UI:   http://127.0.0.1:8002/docs"
echo "  • ReDoc:        http://127.0.0.1:8002/redoc"
echo "  • OpenAPI:      http://127.0.0.1:8002/openapi.json"
echo "  • Health:       http://127.0.0.1:8002/api/v1/health"
echo ""
echo -e "${GREEN}Once DNS is configured:${NC}"
echo "  • https://docs.hiva.chat/docs"
echo "  • https://docs.hiva.chat/redoc"
echo ""
echo -e "${YELLOW}Next Steps:${NC}"
echo "  1. Edit $INSTALL_DIR/.env with your actual credentials"
echo "  2. Add DNS record in Cloudflare: docs.hiva.chat → $(curl -s icanhazip.com 2>/dev/null || echo 'YOUR_SERVER_IP')"
echo "  3. Restart: docker-compose -f docker-compose.docs.yml restart"
echo ""
echo -e "${BLUE}Commands:${NC}"
echo "  cd $INSTALL_DIR"
echo "  docker-compose -f docker-compose.docs.yml logs -f   # View logs"
echo "  docker-compose -f docker-compose.docs.yml stop      # Stop"
echo "  ./verify.sh                                         # Verify"
echo ""
