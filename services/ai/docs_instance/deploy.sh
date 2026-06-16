#!/bin/bash
# =============================================================================
# HIVA Engine - Documentation Instance Deployment Script
# =============================================================================
#
# Usage: ./deploy.sh [command]
# Commands:
#   deploy    - Full deployment of docs instance
#   update    - Update existing deployment
#   status    - Check status of services
#   logs      - View logs
#   stop      - Stop docs instance
#   verify    - Run verification tests
#
# =============================================================================

set -e  # Exit on error

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.docs.yml"
ENV_FILE="$SCRIPT_DIR/.env"
NGINX_CONF="$SCRIPT_DIR/nginx/docs.hiva.chat.conf"

# Functions
log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

log_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

check_prerequisites() {
    log_info "Checking prerequisites..."
    
    # Check docker
    if ! command -v docker &> /dev/null; then
        log_error "Docker is not installed"
        exit 1
    fi
    
    # Check docker-compose
    if ! command -v docker-compose &> /dev/null; then
        log_error "Docker Compose is not installed"
        exit 1
    fi
    
    # Check env file
    if [ ! -f "$ENV_FILE" ]; then
        log_warning ".env file not found, copying from example..."
        cp "$SCRIPT_DIR/.env.example" "$ENV_FILE"
        log_warning "Please edit $ENV_FILE with your configuration"
        exit 1
    fi
    
    # Check nginx
    if ! command -v nginx &> /dev/null; then
        log_warning "Nginx not found - you'll need to install and configure it manually"
    fi
    
    log_success "Prerequisites check passed"
}

deploy() {
    log_info "Starting deployment of HIVA Engine Documentation Instance..."
    
    check_prerequisites
    
    # Load environment variables
    export $(grep -v '^#' "$ENV_FILE" | xargs)
    
    # Verify ENABLE_API_DOCS is true
    if [ "$ENABLE_API_DOCS" != "true" ]; then
        log_error "ENABLE_API_DOCS must be 'true' for documentation instance"
        log_error "Current value: $ENABLE_API_DOCS"
        exit 1
    fi
    
    log_info "ENABLE_API_DOCS=$ENABLE_API_DOCS ✓"
    
    # Build and start containers
    log_info "Building and starting containers..."
    cd "$SCRIPT_DIR"
    docker-compose -f "$COMPOSE_FILE" build
    docker-compose -f "$COMPOSE_FILE" up -d
    
    # Wait for health check
    log_info "Waiting for service to be healthy..."
    sleep 5
    
    # Check health
    for i in {1..10}; do
        if curl -s http://127.0.0.1:8002/api/v1/health > /dev/null 2>&1; then
            log_success "Service is healthy!"
            break
        fi
        log_info "Health check attempt $i/10..."
        sleep 3
    done
    
    # Configure nginx
    if command -v nginx &> /dev/null; then
        configure_nginx
    fi
    
    log_success "Deployment complete!"
    log_info "Documentation available at: https://docs.hiva.chat"
    log_info "Swagger UI: https://docs.hiva.chat/docs"
    log_info "ReDoc: https://docs.hiva.chat/redoc"
}

configure_nginx() {
    log_info "Configuring Nginx..."
    
    # Copy nginx config
    if [ -f "$NGINX_CONF" ]; then
        sudo cp "$NGINX_CONF" /etc/nginx/sites-available/docs.hiva.chat.conf
        
        # Enable site
        if [ ! -L /etc/nginx/sites-enabled/docs.hiva.chat.conf ]; then
            sudo ln -s /etc/nginx/sites-available/docs.hiva.chat.conf /etc/nginx/sites-enabled/
            log_success "Nginx site enabled"
        fi
        
        # Test nginx config
        if sudo nginx -t; then
            sudo systemctl reload nginx
            log_success "Nginx reloaded"
        else
            log_error "Nginx configuration test failed"
            exit 1
        fi
    else
        log_warning "Nginx config not found at $NGINX_CONF"
    fi
}

update() {
    log_info "Updating documentation instance..."
    
    cd "$SCRIPT_DIR"
    
    # Pull latest images
    docker-compose -f "$COMPOSE_FILE" pull
    
    # Rebuild if needed
    docker-compose -f "$COMPOSE_FILE" build
    
    # Restart with zero downtime
    docker-compose -f "$COMPOSE_FILE" up -d
    
    # Clean up old images
    docker image prune -f
    
    log_success "Update complete!"
}

status() {
    log_info "Checking status..."
    
    cd "$SCRIPT_DIR"
    docker-compose -f "$COMPOSE_FILE" ps
    
    echo ""
    log_info "Health check:"
    curl -s http://127.0.0.1:8002/api/v1/health | jq . 2>/dev/null || curl -s http://127.0.0.1:8002/api/v1/health
}

logs() {
    cd "$SCRIPT_DIR"
    docker-compose -f "$COMPOSE_FILE" logs -f
}

stop() {
    log_info "Stopping documentation instance..."
    
    cd "$SCRIPT_DIR"
    docker-compose -f "$COMPOSE_FILE" down
    
    log_success "Stopped"
}

verify() {
    log_info "Running verification tests..."
    
    local failed=0
    
    # Test 1: Local health check
    echo -n "1. Local health check (http://127.0.0.1:8002/api/v1/health): "
    if curl -s http://127.0.0.1:8002/api/v1/health > /dev/null 2>&1; then
        echo -e "${GREEN}PASS${NC}"
    else
        echo -e "${RED}FAIL${NC}"
        failed=$((failed + 1))
    fi
    
    # Test 2: Docs endpoint
    echo -n "2. Swagger UI (/docs): "
    if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/docs | grep -q "200"; then
        echo -e "${GREEN}PASS${NC}"
    else
        echo -e "${RED}FAIL${NC}"
        failed=$((failed + 1))
    fi
    
    # Test 3: ReDoc endpoint
    echo -n "3. ReDoc (/redoc): "
    if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/redoc | grep -q "200"; then
        echo -e "${GREEN}PASS${NC}"
    else
        echo -e "${RED}FAIL${NC}"
        failed=$((failed + 1))
    fi
    
    # Test 4: OpenAPI JSON
    echo -n "4. OpenAPI JSON (/openapi.json): "
    if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/openapi.json | grep -q "200"; then
        echo -e "${GREEN}PASS${NC}"
    else
        echo -e "${RED}FAIL${NC}"
        failed=$((failed + 1))
    fi
    
    # Test 5: API endpoint
    echo -n "5. API endpoint (/api/v1/health): "
    if curl -s http://127.0.0.1:8002/api/v1/health | grep -q "healthy"; then
        echo -e "${GREEN}PASS${NC}"
    else
        echo -e "${RED}FAIL${NC}"
        failed=$((failed + 1))
    fi
    
    # Test 6: Check environment variable
    echo -n "6. ENABLE_API_DOCS=true: "
    local env_value
    env_value=$(docker exec hiva-docs-instance printenv ENABLE_API_DOCS 2>/dev/null || echo "false")
    if [ "$env_value" = "true" ]; then
        echo -e "${GREEN}PASS${NC}"
    else
        echo -e "${RED}FAIL${NC} (value: $env_value)"
        failed=$((failed + 1))
    fi
    
    echo ""
    if [ $failed -eq 0 ]; then
        log_success "All tests passed!"
    else
        log_error "$failed test(s) failed"
        exit 1
    fi
}

# Main command handler
case "${1:-deploy}" in
    deploy)
        deploy
        ;;
    update)
        update
        ;;
    status)
        status
        ;;
    logs)
        logs
        ;;
    stop)
        stop
        ;;
    verify)
        verify
        ;;
    *)
        echo "Usage: $0 {deploy|update|status|logs|stop|verify}"
        exit 1
        ;;
esac
