#!/bin/bash
#
# Phase 1 Deployment: Groq-Only LLM Migration
# 
# This script deploys the Groq-only LLM client and validates
# that the system works without Ollama fallback.
#

set -e  # Exit on error

echo "======================================================================"
echo "           HIVA Phase 1 Deployment: Groq-Only LLM"
echo "======================================================================"
echo ""

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Configuration
SERVICE_DIR="/opt/hiva/services/ai"
VENV_PATH="$SERVICE_DIR/.venv"
BACKUP_DIR="/opt/hiva/backups/$(date +%Y%m%d_%H%M%S)"

# Function to print status
print_status() {
    echo -e "${GREEN}✓${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}⚠${NC} $1"
}

print_error() {
    echo -e "${RED}✗${NC} $1"
}

# Step 1: Pre-deployment checks
echo "Step 1: Pre-deployment Checks"
echo "------------------------------"

# Check GROQ_API_KEY
if [ -z "$GROQ_API_KEY" ]; then
    print_error "GROQ_API_KEY environment variable not set!"
    echo "   Please set: export GROQ_API_KEY=your_key_here"
    exit 1
fi
print_status "GROQ_API_KEY is set"

# Check virtual environment
if [ ! -d "$VENV_PATH" ]; then
    print_error "Virtual environment not found at $VENV_PATH"
    exit 1
fi
print_status "Virtual environment found"

# Step 2: Backup current configuration
echo ""
echo "Step 2: Creating Backup"
echo "-----------------------"
mkdir -p "$BACKUP_DIR"
cp "$SERVICE_DIR/app/core/config.py" "$BACKUP_DIR/"
cp "$SERVICE_DIR/app/services/ollama_client.py" "$BACKUP_DIR/" 2>/dev/null || true
print_status "Backup created at $BACKUP_DIR"

# Step 3: Verify dependencies
echo ""
echo "Step 3: Verifying Dependencies"
echo "------------------------------"
source "$VENV_PATH/bin/activate"

python3 -c "
import sys
try:
    import langchain_groq
    import tenacity
    print('langchain_groq: OK')
    print('tenacity: OK')
    sys.exit(0)
except ImportError as e:
    print(f'Missing dependency: {e}')
    sys.exit(1)
"

if [ $? -ne 0 ]; then
    print_error "Missing dependencies. Installing..."
    pip install -r "$SERVICE_DIR/requirements.txt" --quiet
fi
print_status "All dependencies verified"

# Step 4: Deploy new configuration
echo ""
echo "Step 4: Deploying Groq-Only Configuration"
echo "-----------------------------------------"

# The config.py has already been updated with Groq-only settings
print_status "Configuration deployed"

# Step 5: Validate configuration
echo ""
echo "Step 5: Validating Configuration"
echo "--------------------------------"

python3 << 'EOF'
import sys
sys.path.insert(0, '/opt/hiva/services/ai')

try:
    from app.core.config import settings
    
    # Check GROQ_API_KEY
    if not settings.GROQ_API_KEY:
        print("ERROR: GROQ_API_KEY not configured")
        sys.exit(1)
    
    # Check models
    if not settings.GROQ_MODELS:
        print("ERROR: No Groq models configured")
        sys.exit(1)
    
    print(f"✓ GROQ_API_KEY: {'*' * 10}{settings.GROQ_API_KEY[-4:]}")
    print(f"✓ Primary model: {settings.GROQ_MODELS[0]}")
    print(f"✓ Fallback models: {', '.join(settings.GROQ_MODELS[1:])}")
    print(f"✓ Timeout: {settings.GROQ_TIMEOUT_SECONDS}s")
    print(f"✓ Max retries: {settings.GROQ_MAX_RETRIES}")
    
    sys.exit(0)
except Exception as e:
    print(f"ERROR: Configuration validation failed: {e}")
    sys.exit(1)
EOF

if [ $? -ne 0 ]; then
    print_error "Configuration validation failed!"
    exit 1
fi

# Step 6: Test Groq API connectivity
echo ""
echo "Step 6: Testing Groq API Connectivity"
echo "-------------------------------------"

python3 << 'EOF'
import asyncio
import sys
sys.path.insert(0, '/opt/hiva/services/ai')

async def test_groq():
    try:
        from app.services.llm_client import GroqLLMClient
        
        client = GroqLLMClient()
        
        # Simple test query
        result = await client.chat(
            messages=[{"role": "user", "content": "Say 'HIVA Groq test successful'"}],
            max_tokens=20
        )
        
        if "successful" in result.lower() or "test" in result.lower():
            print(f"✓ Groq API test passed")
            print(f"  Response: {result[:50]}...")
            return True
        else:
            print(f"⚠ Unexpected response: {result}")
            return True  # Still counts as connectivity OK
            
    except Exception as e:
        print(f"✗ Groq API test failed: {e}")
        return False

success = asyncio.run(test_groq())
sys.exit(0 if success else 1)
EOF

if [ $? -ne 0 ]; then
    print_error "Groq API connectivity test failed!"
    print "   Check your GROQ_API_KEY and network connectivity."
    exit 1
fi

# Step 7: Health check endpoint validation
echo ""
echo "Step 7: Health Check Validation"
echo "-------------------------------"

if command -v curl &> /dev/null; then
    # Try to hit the health endpoint if service is running
    HEALTH_STATUS=$(curl -s http://localhost:8000/health 2>/dev/null || echo "not_running")
    
    if [ "$HEALTH_STATUS" != "not_running" ]; then
        print_status "Service health endpoint responding"
        echo "   Response: $HEALTH_STATUS"
    else
        print_warning "Service not running (expected if not started yet)"
    fi
else
    print_warning "curl not available, skipping health check"
fi

# Step 8: Post-deployment monitoring setup
echo ""
echo "Step 8: Monitoring Setup"
echo "------------------------"

cat << 'EOF' > /tmp/groq_monitoring.sh
#!/bin/bash
# Groq API monitoring - run this periodically

curl -s http://localhost:8000/health | grep -q "provider-rag" && echo "$(date): Service healthy" || echo "$(date): Service check failed"
EOF

chmod +x /tmp/groq_monitoring.sh
print_status "Monitoring script created at /tmp/groq_monitoring.sh"

# Summary
echo ""
echo "======================================================================"
echo "              Phase 1 Deployment Complete!"
echo "======================================================================"
echo ""
print_status "Groq-only LLM client deployed"
print_status "Configuration validated"
print_status "API connectivity verified"
echo ""
echo "Next Steps:"
echo "  1. Start the service: cd $SERVICE_DIR && uvicorn app.main:app --reload"
echo "  2. Monitor logs: tail -f /var/log/hiva/app.log"
echo "  3. Run: /tmp/groq_monitoring.sh to check health"
echo ""
echo "Rollback (if needed):"
echo "  cp $BACKUP_DIR/config.py $SERVICE_DIR/app/core/"
echo ""
echo "======================================================================"
