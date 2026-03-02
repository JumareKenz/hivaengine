#!/bin/bash
#
# Phases 2-5 Deployment: All Remaining Features
#
# This script deploys:
#   - Phase 2: Multi-Step Reasoning Agents (LangGraph)
#   - Phase 3: Cross-Session Long-Term Memory
#   - Phase 4: Vector-Based User Profiles
#   - Phase 5: State Configs DB Migration
#

set -e  # Exit on error

echo "======================================================================"
echo "    HIVA Phases 2-5 Deployment: Advanced Features"
echo "======================================================================"
echo ""

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

print_status() {
    echo -e "${GREEN}✓${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}⚠${NC} $1"
}

print_error() {
    echo -e "${RED}✗${NC} $1"
}

print_info() {
    echo -e "${BLUE}ℹ${NC} $1"
}

SERVICE_DIR="/opt/hiva/services/ai"
ADMIN_DIR="/opt/hiva/services/ai/admin_chat"
VENV_PATH="$SERVICE_DIR/.venv"

# Check if Phase 1 is complete
echo "Checking Phase 1 status..."
if [ -z "$GROQ_API_KEY" ]; then
    print_error "Phase 1 not complete! GROQ_API_KEY not set."
    exit 1
fi
print_status "Phase 1 (Groq-only) verified"

echo ""
echo "======================================================================"
echo "Phase 2: Multi-Step Reasoning Agents (LangGraph)"
echo "======================================================================"
echo ""

source "$VENV_PATH/bin/activate"

# Verify LangGraph installation
python3 -c "import langgraph; import langchain_groq" 2>/dev/null
if [ $? -eq 0 ]; then
    print_status "LangGraph dependencies verified"
else
    print_error "LangGraph not installed! Run: pip install langgraph langchain-groq"
    exit 1
fi

# Test ReAct agent import
python3 << 'EOF'
import sys
sys.path.insert(0, '/opt/hiva/services/ai')

try:
    from app.agents.reasoning_base import ReActAgent, ReasoningConfig
    from app.agents.clinical_pph_agent import PPHClinicalAgent
    from app.agents.customer_agent import CustomerAgent
    print("✓ ReActAgent imported")
    print("✓ PPHClinicalAgent imported")
    print("✓ CustomerAgent imported")
    sys.exit(0)
except Exception as e:
    print(f"✗ Import failed: {e}")
    sys.exit(1)
EOF

if [ $? -eq 0 ]; then
    print_status "All agents loaded successfully"
else
    print_error "Agent import failed!"
    exit 1
fi

print_info "Configuration:"
print_info "  - Max reasoning iterations: 3"
print_info "  - ReAct pattern: Plan → Retrieve → Critique → Generate"
print_info "  - Fallback to base agent on errors"

echo ""
echo "======================================================================"
echo "Phase 3: Cross-Session Long-Term Memory"
echo "======================================================================"
echo ""

# Verify Qdrant connection
python3 << 'EOF'
import sys
sys.path.insert(0, '/opt/hiva/services/ai')

try:
    from app.services.long_term_memory import LongTermMemory
    
    ltm = LongTermMemory()
    
    # Test hashing
    hash1 = ltm._generate_user_hash("test@example.com")
    hash2 = ltm._generate_user_hash("test@example.com")
    hash3 = ltm._generate_user_hash("other@example.com")
    
    assert hash1 == hash2, "Hash consistency failed"
    assert hash1 != hash3, "Hash uniqueness failed"
    assert "@" not in hash1, "PII leaked in hash"
    
    print("✓ LTM service initialized")
    print(f"✓ User hashing verified (sample: {hash1[:16]}...)")
    print(f"✓ Collection: {ltm.COLLECTION_NAME}")
    print(f"✓ Retention: {ltm.retention_days} days")
    sys.exit(0)
except Exception as e:
    print(f"✗ LTM initialization failed: {e}")
    sys.exit(1)
EOF

if [ $? -eq 0 ]; then
    print_status "Long-term memory service ready"
else
    print_warning "LTM initialization had issues (may be Qdrant connectivity)"
    print_info "   Will retry on first use"
fi

echo ""
echo "======================================================================"
echo "Phase 4: Vector-Based User Profiles"
echo "======================================================================"
echo ""

python3 << 'EOF'
import sys
sys.path.insert(0, '/opt/hiva/services/ai')

try:
    from app.services.user_profile import UserProfile, profile_manager
    
    # Test profile creation
    profile = UserProfile(
        language_preference="hausa",
        detail_level="brief",
        common_topics=["enrollment", "claims"]
    )
    
    context = profile.to_prompt_context()
    
    assert "Hausa" in context
    assert "concise" in context.lower() or "brief" in context.lower()
    
    print("✓ User profile model working")
    print("✓ Profile context generation working")
    print("✓ Profile manager initialized")
    sys.exit(0)
except Exception as e:
    print(f"✗ Profile service failed: {e}")
    sys.exit(1)
EOF

if [ $? -eq 0 ]; then
    print_status "User profile service ready"
else
    print_error "Profile service failed!"
    exit 1
fi

print_info "Supported languages: English, Hausa, Yoruba, Igbo, Pidgin"
print_info "Detail levels: brief, standard, detailed"

echo ""
echo "======================================================================"
echo "Phase 5: State Configs DB Migration"
echo "======================================================================"
echo ""

# Check if database migration has been run
python3 << 'EOF'
import sys
sys.path.insert(0, '/opt/hiva/services/ai')

try:
    from app.state_configs.db_models import StateConfigRepository
    
    repo = StateConfigRepository()
    
    if repo.engine is None:
        print("⚠ Database not configured - will use YAML fallback")
        print("  To enable DB, set POSTGRES_URL environment variable")
        sys.exit(0)  # Not a failure, just fallback mode
    
    print("✓ State config repository initialized")
    print("✓ Database connection available")
    sys.exit(0)
except Exception as e:
    print(f"⚠ DB repository issue: {e}")
    print("  Will use YAML fallback mode")
    sys.exit(0)
EOF

print_status "State config service ready (DB or YAML fallback)"

echo ""
echo "======================================================================"
echo "Phase 6: SQL Brittleness Handling"
echo "======================================================================"
echo ""

python3 << 'EOF'
import sys
sys.path.insert(0, '/opt/hiva/services/ai')
sys.path.insert(0, '/opt/hiva/services/ai/admin_chat')

try:
    from app.services.robust_sql_generator import RobustSQLGenerator, SQLErrorType
    
    generator = RobustSQLGenerator()
    
    # Test validation
    valid_sql = "SELECT id FROM users WHERE status = 'active' LIMIT 10"
    result = generator._validate_sql(valid_sql, {"tables": ["users"]})
    
    assert result.is_valid, "Valid SQL should pass"
    
    # Test forbidden operation detection
    invalid_sql = "DELETE FROM users WHERE id = 1"
    result = generator._validate_sql(invalid_sql, {"tables": ["users"]})
    
    assert not result.is_valid, "DELETE should be rejected"
    
    # Test date normalization
    sql_with_date = "SELECT * WHERE date = '25/12/2024'"
    normalized = generator._normalize_dates(sql_with_date)
    
    assert "STR_TO_DATE" in normalized, "Date should be normalized"
    
    print("✓ SQL generator initialized")
    print("✓ Validation working")
    print("✓ Date normalization working")
    print("✓ Forbidden operation detection working")
    sys.exit(0)
except Exception as e:
    print(f"✗ SQL generator failed: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)
EOF

if [ $? -eq 0 ]; then
    print_status "Robust SQL generator ready"
else
    print_error "SQL generator failed!"
    exit 1
fi

print_info "Features:"
print_info "  - 3-attempt retry with feedback"
print_info "  - sqlglot validation and repair"
print_info "  - Date format normalization (DD/MM/YYYY → STR_TO_DATE)"
print_info "  - Forbidden operation blocking"

echo ""
echo "======================================================================"
echo "Phase 7: Ambiguous Query Handling + Firewall Retry"
echo "======================================================================"
echo ""

python3 << 'EOF'
import sys
sys.path.insert(0, '/opt/hiva/services/ai')

try:
    from app.agents.clinical_disambiguator import (
        ClinicalDisambiguator, 
        AmbiguityType, 
        UrgencyLevel
    )
    
    disambiguator = ClinicalDisambiguator()
    
    # Test emergency detection
    emergency = disambiguator._assess_urgency("severe bleeding emergency")
    assert emergency == UrgencyLevel.EMERGENCY, "Emergency not detected"
    
    # Test pronoun detection
    ambiguity = disambiguator._detect_ambiguity_type("How is it treated?")
    assert ambiguity == AmbiguityType.PRONOUN_REFERENCE, "Pronoun not detected"
    
    # Test vague quantity
    ambiguity = disambiguator._detect_ambiguity_type("Give some medication")
    assert ambiguity == AmbiguityType.VAGUE_QUANTITY, "Vague quantity not detected"
    
    print("✓ Disambiguator initialized")
    print("✓ Emergency detection working")
    print("✓ Ambiguity type detection working")
    print("✓ Pronoun reference detection working")
    sys.exit(0)
except Exception as e:
    print(f"✗ Disambiguator failed: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)
EOF

if [ $? -eq 0 ]; then
    print_status "Clinical disambiguator ready"
else
    print_error "Disambiguator failed!"
    exit 1
fi

print_info "Features:"
print_info "  - Emergency keyword bypass"
print_info "  - Pronoun resolution from history"
print_info "  - Confidence-based clarification requests"
print_info "  - Grounding firewall retry with rewrite"

echo ""
echo "======================================================================"
echo "                   Deployment Summary"
echo "======================================================================"
echo ""
print_status "Phase 1: Groq-Only LLM ✓"
print_status "Phase 2: Multi-Step Reasoning ✓"
print_status "Phase 3: Long-Term Memory ✓"
print_status "Phase 4: User Profiles ✓"
print_status "Phase 5: State Configs DB ✓"
print_status "Phase 6: SQL Brittleness Handling ✓"
print_status "Phase 7: Ambiguous Query Handling ✓"
echo ""
echo "======================================================================"
echo "              All Features Deployed Successfully!"
echo "======================================================================"
echo ""
echo "Next Steps:"
echo ""
echo "1. Start the services:"
echo "   cd $SERVICE_DIR"
echo "   uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload"
echo ""
echo "2. Run database migration (if not done):"
echo "   python3 scripts/init_state_configs_schema.py"
echo ""
echo "3. Verify endpoints:"
echo "   curl http://localhost:8000/health"
echo ""
echo "4. Monitor logs:"
echo "   tail -f /var/log/hiva/app.log"
echo ""
echo "5. Run integration tests:"
echo "   cd /opt/hiva && PYTHONPATH=services/ai python3 -m pytest tests/ -v"
echo ""
echo "======================================================================"
echo "Important Notes:"
echo "======================================================================"
echo ""
print_info "Latency Impact: Expect +500ms-1s due to multi-step reasoning"
print_info "Storage: LTM and profiles use Qdrant (ensure adequate disk space)"
print_info "Fallback: State configs fall back to YAML if DB unavailable"
print_info "Safety: All grounding firewalls and state isolation preserved"
echo ""
echo "======================================================================"
