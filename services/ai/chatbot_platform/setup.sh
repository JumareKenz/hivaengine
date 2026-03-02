#!/bin/bash
# HIVA Chatbot Platform Setup Script
# Usage: ./setup.sh [docker|local]

set -e

SERVICE_DIR="/opt/hiva/services/ai/chatbot_platform"
cd "$SERVICE_DIR"

echo "=========================================="
echo "HIVA Chatbot Platform Setup"
echo "=========================================="

MODE=${1:-docker}

if [ "$MODE" = "docker" ]; then
    echo "Setting up with Docker Compose..."
    
    # Check Docker is installed
    if ! command -v docker &> /dev/null; then
        echo "Error: Docker is not installed"
        exit 1
    fi
    
    if ! command -v docker-compose &> /dev/null; then
        echo "Error: docker-compose is not installed"
        exit 1
    fi
    
    # Create .env if it doesn't exist
    if [ ! -f .env ]; then
        echo "Creating .env from template..."
        cp .env.example .env
        # Generate a secure platform admin key
        PLATFORM_KEY=$(openssl rand -hex 32 2>/dev/null || python3 -c "import secrets; print(secrets.token_hex(32))")
        sed -i "s/PLATFORM_ADMIN_KEY=.*/PLATFORM_ADMIN_KEY=$PLATFORM_KEY/" .env
        echo "✓ Generated platform admin key"
        echo "⚠️  IMPORTANT: Edit .env to set your GROQ_API_KEY and other settings"
    fi
    
    # Start services
    echo "Starting services..."
    docker-compose up -d
    
    # Wait for PostgreSQL to be ready
    echo "Waiting for PostgreSQL to be ready..."
    sleep 5
    until docker-compose exec -T postgres pg_isready -U hiva > /dev/null 2>&1; do
        echo -n "."
        sleep 2
    done
    echo " ✓"
    
    # Run migrations
    echo "Running database migrations..."
    docker-compose exec chatbot-platform alembic upgrade head
    
    echo ""
    echo "=========================================="
    echo "Setup complete!"
    echo "=========================================="
    echo ""
    echo "Services running:"
    echo "  - API:        http://localhost:8400"
    echo "  - PostgreSQL: localhost:5433"
    echo "  - Redis:      localhost:6380"
    echo ""
    echo "Next steps:"
    echo "  1. Edit .env to add your GROQ_API_KEY"
    echo "  2. Restart: docker-compose restart chatbot-platform"
    echo "  3. Test: curl http://localhost:8400/"
    echo ""
    echo "Platform admin key (save this!):"
    grep PLATFORM_ADMIN_KEY .env | head -1
    
elif [ "$MODE" = "local" ]; then
    echo "Setting up for local development..."
    
    # Check Python version
    PYTHON_VERSION=$(python3 --version 2>&1 | awk '{print $2}')
    echo "Python version: $PYTHON_VERSION"
    
    # Create virtual environment
    if [ ! -d "venv" ]; then
        echo "Creating virtual environment..."
        python3 -m venv venv
    fi
    
    # Activate and install dependencies
    echo "Installing dependencies..."
    source venv/bin/activate
    pip install --upgrade pip
    pip install -r requirements.txt
    
    # Create .env if it doesn't exist
    if [ ! -f .env ]; then
        echo "Creating .env from template..."
        cp .env.example .env
        echo "⚠️  IMPORTANT: Edit .env with your database and API keys"
    fi
    
    echo ""
    echo "=========================================="
    echo "Setup complete!"
    echo "=========================================="
    echo ""
    echo "Next steps:"
    echo "  1. Ensure PostgreSQL with pgvector is running"
    echo "  2. Ensure Redis is running"
    echo "  3. Edit .env with your configuration"
    echo "  4. Run migrations: alembic upgrade head"
    echo "  5. Start Celery: celery -A celery_app worker --loglevel=info"
    echo "  6. Start API: uvicorn main:app --reload --port 8400"
    echo ""
    
else
    echo "Usage: ./setup.sh [docker|local]"
    echo ""
    echo "Options:"
    echo "  docker  - Use Docker Compose (recommended)"
    echo "  local   - Local development setup"
    exit 1
fi
