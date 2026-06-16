#!/bin/bash
# =============================================================================
# HIVA Engine - Documentation Instance One-Line Installer
# =============================================================================
#
# Usage: curl -fsSL https://your-domain.com/install_docs_instance.sh | bash
# Or: wget -qO- https://your-domain.com/install_docs_instance.sh | bash
#
# This script will:
# 1. Download and extract the docs_instance package
# 2. Set up environment configuration
# 3. Deploy the documentation instance
# 4. Configure nginx (optional)
#
# =============================================================================

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Configuration
INSTALL_DIR="/opt/hiva/services/ai/docs_instance"
DOWNLOAD_URL="${DOWNLOAD_URL:-https://github.com/yourorg/hiva/releases/download/latest/docs_instance.tar.gz}"
NGINX_ENABLED="${NGINX_ENABLED:-true}"

# Logging functions
log_info() { echo -e "${BLUE}[INFO]${NC} $1"; }
log_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
log_warning() { echo -e "${YELLOW}[WARNING]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# Print banner
print_banner() {
    echo ""
    echo "╔══════════════════════════════════════════════════════════════╗"
    echo "║          HIVA Engine - Documentation Instance                ║"
    echo "║                   One-Line Installer                         ║"
    echo "╚══════════════════════════════════════════════════════════════╝"
    echo ""
}

# Check if running as root for nginx config
check_root() {
    if [ "$EUID" -ne 0 ] && [ "$NGINX_ENABLED" = "true" ]; then
        log_warning "Not running as root. Nginx configuration will be skipped."
        log_info "Run with sudo for full installation including nginx."
        NGINX_ENABLED="false"
    fi
}

# Check prerequisites
check_prerequisites() {
    log_info "Checking prerequisites..."
    
    # Check docker
    if ! command -v docker &> /dev/null; then
        log_error "Docker is not installed. Please install Docker first:"
        log_info "  curl -fsSL https://get.docker.com | sh"
        exit 1
    fi
    
    # Check docker-compose
    if ! command -v docker-compose &> /dev/null; then
        log_error "Docker Compose is not installed. Please install it first."
        exit 1
    fi
    
    log_success "Prerequisites check passed"
}

# Download and extract package
download_package() {
    log_info "Downloading documentation instance package..."
    
    # Create temporary directory
    TMP_DIR=$(mktemp -d)
    cd "$TMP_DIR"
    
    # Download
    if command -v curl &> /dev/null; then
        curl -fsSL "$DOWNLOAD_URL" -o docs_instance.tar.gz
    elif command -v wget &> /dev/null; then
        wget -q "$DOWNLOAD_URL" -O docs_instance.tar.gz
    else
        log_error "Neither curl nor wget found. Please install one of them."
        exit 1
    fi
    
    # Check if download was successful
    if [ ! -f "docs_instance.tar.gz" ]; then
        log_error "Failed to download package from $DOWNLOAD_URL"
        exit 1
    fi
    
    log_success "Package downloaded"
    
    # Extract
    log_info "Extracting package to $INSTALL_DIR..."
    mkdir -p "$INSTALL_DIR"
    tar -xzf docs_instance.tar.gz -C "$(dirname $INSTALL_DIR)"
    
    log_success "Package extracted to $INSTALL_DIR"
    
    # Cleanup
    cd -
    rm -rf "$TMP_DIR"
}

# Alternative: Create files locally (for testing without download)
create_files_locally() {
    log_info "Creating documentation instance files..."
    
    mkdir -p "$INSTALL_DIR"
    cd "$INSTALL_DIR"
    
    # Create directory structure
    mkdir -p nginx config logs
    
    log_success "Directory structure created"
}

# Configure environment
configure_environment() {
    log_info "Configuring environment..."
    
    cd "$INSTALL_DIR"
    
    # Create .env from example if it doesn't exist
    if [ ! -f ".env" ]; then
        if [ -f ".env.example" ]; then
            cp .env.example .env
            log_info "Created .env from example"
        fi
    fi
    
    # Prompt for critical values if not set
    if [ -f ".env" ]; then
        # Check if PLATFORM_DB_URL is set
        if ! grep -q "^PLATFORM_DB_URL=.*://" .env 2>/dev/null; then
            log_warning "PLATFORM_DB_URL not configured in .env"
            log_info "Please edit $INSTALL_DIR/.env and set your database URL"
        fi
        
        # Check if GROQ_API_KEY is set
        if ! grep -q "^GROQ_API_KEY=gsk_" .env 2>/dev/null; then
            log_warning "GROQ_API_KEY not configured in .env"
            log_info "Please edit $INSTALL_DIR/.env and set your API key"
        fi
    fi
    
    log_success "Environment configured"
}

# Deploy with Docker
deploy_docker() {
    log_info "Deploying documentation instance with Docker..."
    
    cd "$INSTALL_DIR"
    
    # Make scripts executable
    chmod +x deploy.sh verify.sh 2>/dev/null || true
    
    # Run deployment
    if [ -f "deploy.sh" ]; then
        ./deploy.sh deploy
    else
        # Fallback to docker-compose directly
        docker-compose -f docker-compose.docs.yml pull 2>/dev/null || true
        docker-compose -f docker-compose.docs.yml up -d
        
        # Wait for health check
        log_info "Waiting for service to be healthy..."
        sleep 5
        
        for i in {1..10}; do
            if curl -s http://127.0.0.1:8002/api/v1/health > /dev/null 2>&1; then
                log_success "Service is healthy!"
                break
            fi
            log_info "Health check attempt $i/10..."
            sleep 3
        done
    fi
    
    log_success "Docker deployment complete"
}

# Configure nginx
configure_nginx() {
    if [ "$NGINX_ENABLED" != "true" ]; then
        log_info "Skipping nginx configuration (run with sudo to enable)"
        return
    fi
    
    log_info "Configuring nginx..."
    
    if [ ! -f "$INSTALL_DIR/nginx/docs.hiva.chat.conf" ]; then
        log_warning "Nginx config not found at $INSTALL_DIR/nginx/docs.hiva.chat.conf"
        return
    fi
    
    # Copy nginx config
    cp "$INSTALL_DIR/nginx/docs.hiva.chat.conf" /etc/nginx/sites-available/
    
    # Enable site
    if [ ! -L /etc/nginx/sites-enabled/docs.hiva.chat.conf ]; then
        ln -sf /etc/nginx/sites-available/docs.hiva.chat.conf /etc/nginx/sites-enabled/
        log_success "Nginx site enabled"
    fi
    
    # Test nginx config
    if nginx -t; then
        systemctl reload nginx
        log_success "Nginx reloaded"
    else
        log_error "Nginx configuration test failed"
        exit 1
    fi
}

# Run verification
run_verification() {
    log_info "Running verification tests..."
    
    cd "$INSTALL_DIR"
    
    if [ -f "verify.sh" ]; then
        ./verify.sh || true
    else
        # Manual verification
        log_info "Testing local endpoints..."
        
        # Test docs instance
        echo -n "Docs health: "
        curl -s http://127.0.0.1:8002/api/v1/health | jq -r '.status' 2>/dev/null || echo "N/A"
        
        echo -n "Docs endpoint: "
        curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/docs
        echo ""
        
        # Test via nginx if configured
        if [ "$NGINX_ENABLED" = "true" ]; then
            echo -n "Via nginx (HTTPS): "
            curl -s -o /dev/null -w "%{http_code}" https://docs.hiva.chat/api/v1/health 2>/dev/null || echo "N/A (DNS may not be ready)"
        fi
    fi
}

# Print summary
print_summary() {
    echo ""
    echo "╔══════════════════════════════════════════════════════════════╗"
    echo "║                   Installation Complete!                     ║"
    echo "╚══════════════════════════════════════════════════════════════╝"
    echo ""
    echo -e "${GREEN}Documentation instance deployed successfully!${NC}"
    echo ""
    echo "URLs:"
    echo "  • Swagger UI:     https://docs.hiva.chat/docs"
    echo "  • ReDoc:          https://docs.hiva.chat/redoc"
    echo "  • OpenAPI JSON:   https://docs.hiva.chat/openapi.json"
    echo "  • Health Check:   https://docs.hiva.chat/api/v1/health"
    echo ""
    echo "Files location: $INSTALL_DIR"
    echo ""
    echo "Commands:"
    echo "  cd $INSTALL_DIR"
    echo "  ./deploy.sh status     # Check status"
    echo "  ./deploy.sh logs       # View logs"
    echo "  ./deploy.sh stop       # Stop instance"
    echo "  ./deploy.sh update     # Update instance"
    echo ""
    echo "Next steps:"
    echo "  1. Configure DNS in Cloudflare:"
    echo "     - Add A record: docs → YOUR_SERVER_IP"
    echo "     - Enable proxy (orange cloud)"
    echo ""
    echo "  2. Edit $INSTALL_DIR/.env with your actual:"
    echo "     - Database URL (use read-only user for security)"
    echo "     - API keys (GROQ, etc.)"
    echo ""
    echo "  3. Restart if you changed .env:"
    echo "     docker-compose -f docker-compose.docs.yml restart"
    echo ""
}

# Main installation flow
main() {
    print_banner
    
    # Parse arguments
    while [[ $# -gt 0 ]]; do
        case $1 in
            --no-nginx)
                NGINX_ENABLED="false"
                shift
                ;;
            --local)
                DOWNLOAD_URL="local"
                shift
                ;;
            --dir)
                INSTALL_DIR="$2"
                shift 2
                ;;
            --help)
                echo "Usage: $0 [OPTIONS]"
                echo ""
                echo "Options:"
                echo "  --no-nginx    Skip nginx configuration"
                echo "  --local       Create files locally (don't download)"
                echo "  --dir PATH    Set installation directory (default: $INSTALL_DIR)"
                echo "  --help        Show this help message"
                echo ""
                echo "Environment variables:"
                echo "  DOWNLOAD_URL  URL to download the package from"
                echo "  NGINX_ENABLED Set to 'false' to skip nginx configuration"
                exit 0
                ;;
            *)
                log_error "Unknown option: $1"
                exit 1
                ;;
        esac
    done
    
    # Run installation steps
    check_root
    check_prerequisites
    
    if [ "$DOWNLOAD_URL" = "local" ]; then
        create_files_locally
    else
        download_package
    fi
    
    configure_environment
    deploy_docker
    configure_nginx
    run_verification
    
    print_summary
}

# Run main function
main "$@"
