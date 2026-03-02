#!/bin/bash
# Deploy HIVA Self-Service Platform
# Usage: ./deploy_self_service.sh [environment]

set -e

ENVIRONMENT=${1:-development}
echo "🚀 Deploying HIVA Self-Service Platform to $ENVIRONMENT"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Helper functions
log_info() {
    echo -e "${GREEN}[INFO]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Check prerequisites
check_prerequisites() {
    log_info "Checking prerequisites..."
    
    command -v docker >/dev/null 2>&1 || { log_error "Docker is required but not installed."; exit 1; }
    command -v docker-compose >/dev/null 2>&1 || { log_error "Docker Compose is required but not installed."; exit 1; }
    
    log_info "Prerequisites check passed ✓"
}

# Database migrations
run_migrations() {
    log_info "Running database migrations..."
    
    cd /opt/hiva/services/ai/chatbot_platform
    
    # Create tables if they don't exist
    python -m alembic upgrade head || {
        log_warn "Migration failed, attempting to create tables directly..."
        python -c "
import asyncio
from app.core.database import engine, Base
from app.models import *

async def create_tables():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

asyncio.run(create_tables())
"
    }
    
    log_info "Migrations completed ✓"
}

# Start Celery workers
start_celery() {
    log_info "Starting Celery workers..."
    
    # Stop any existing workers
    pkill -f "celery.*chatbot_platform" || true
    sleep 2
    
    # Start document processing worker
    celery -A celery_app worker \
        -Q documents \
        --loglevel=info \
        --concurrency=4 \
        --hostname=documents@%h \
        --detach \
        --logfile=/var/log/hiva/celery-documents.log
    
    # Start analytics worker
    celery -A celery_app worker \
        -Q analytics \
        --loglevel=info \
        --concurrency=2 \
        --hostname=analytics@%h \
        --detach \
        --logfile=/var/log/hiva/celery-analytics.log
    
    # Start Celery beat for scheduled tasks
    celery -A celery_app beat \
        --loglevel=info \
        --detach \
        --logfile=/var/log/hiva/celery-beat.log \
        --schedule=/var/lib/hiva/celerybeat-schedule
    
    log_info "Celery workers started ✓"
}

# Deploy dashboard
deploy_dashboard() {
    log_info "Deploying Streamlit dashboard..."
    
    DASHBOARD_DIR="/opt/hiva/services/ai/chatbot_platform/dashboard"
    
    # Install dependencies
    pip install -r $DASHBOARD_DIR/requirements.txt -q
    
    # Create systemd service for dashboard (production)
    if [ "$ENVIRONMENT" = "production" ]; then
        cat > /etc/systemd/system/hiva-dashboard.service << EOF
[Unit]
Description=HIVA Agency Dashboard
After=network.target

[Service]
Type=simple
User=hiva
WorkingDirectory=$DASHBOARD_DIR
Environment=API_URL=https://api.hiva.chat/api/v1
ExecStart=/usr/local/bin/streamlit run app.py --server.port=8501 --server.address=0.0.0.0
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
        
        systemctl daemon-reload
        systemctl enable hiva-dashboard
        systemctl restart hiva-dashboard
        
        log_info "Dashboard deployed as systemd service ✓"
    else
        log_info "Dashboard ready for development: streamlit run $DASHBOARD_DIR/app.py"
    fi
}

# Update nginx configuration
update_nginx() {
    log_info "Updating NGINX configuration..."
    
    # Add dashboard location if not exists
    if ! grep -q "dashboard.hiva.ng" /etc/nginx/sites-available/api.hiva.chat 2>/dev/null; then
        cat >> /etc/nginx/sites-available/api.hiva.chat << 'EOF'

# Dashboard location
location /dashboard {
    proxy_pass http://localhost:8501;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
EOF
        
        nginx -t && systemctl reload nginx
        log_info "NGINX configuration updated ✓"
    fi
}

# Health checks
health_check() {
    log_info "Running health checks..."
    
    # Check API
    API_STATUS=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:8400/api/v1/health || echo "000")
    if [ "$API_STATUS" = "200" ]; then
        log_info "API health check passed ✓"
    else
        log_error "API health check failed (status: $API_STATUS)"
        exit 1
    fi
    
    # Check Celery
    CELERY_STATUS=$(celery -A celery_app inspect ping --timeout=5 2>/dev/null | grep -c "OK" || echo "0")
    if [ "$CELERY_STATUS" -gt 0 ]; then
        log_info "Celery health check passed ✓"
    else
        log_warn "Celery health check failed - workers may still be starting"
    fi
    
    log_info "All health checks completed"
}

# Create required directories
setup_directories() {
    log_info "Setting up directories..."
    
    mkdir -p /var/log/hiva
    mkdir -p /var/lib/hiva
    mkdir -p /tmp/chatbot_platform/uploads
    
    # Set permissions
    chown -R hiva:hiva /var/log/hiva /var/lib/hiva /tmp/chatbot_platform 2>/dev/null || true
    
    log_info "Directories set up ✓"
}

# Main deployment flow
main() {
    log_info "Starting deployment for environment: $ENVIRONMENT"
    
    check_prerequisites
    setup_directories
    run_migrations
    start_celery
    
    if [ "$ENVIRONMENT" = "production" ]; then
        deploy_dashboard
        update_nginx
    fi
    
    sleep 5  # Wait for services to start
    health_check
    
    log_info "Deployment completed successfully! 🎉"
    
    echo ""
    echo "Next steps:"
    echo "  1. Verify dashboard: http://localhost:8501 (dev) / https://dashboard.hiva.ng (prod)"
    echo "  2. Test chatbot creation via API"
    echo "  3. Monitor Celery workers: tail -f /var/log/hiva/celery-*.log"
    echo "  4. Check application logs: docker-compose logs -f chatbot_platform"
}

# Run main function
main "$@"
