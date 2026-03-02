# HIVA 7-Fix Deployment Checklist

**Date:** 2026-02-21  
**Status:** READY FOR DEPLOYMENT

---

## Pre-Deployment Checklist

### Environment Setup
- [ ] GROQ_API_KEY environment variable set
- [ ] PostgreSQL running (for state configs)
- [ ] Qdrant running (for LTM and profiles)
- [ ] Redis running (for caching and pub/sub)
- [ ] Virtual environment activated

### Files Verified
- [ ] All 7 fix implementations complete
- [ ] Deployment scripts created and executable
- [ ] Database migration script ready
- [ ] Verification script ready

---

## Deployment Steps

### Step 1: Install Dependencies
```bash
cd /opt/hiva/services/ai
source .venv/bin/activate
pip install -r requirements.txt
```

**Expected Output:**
```
✅ langgraph installed
✅ langchain_groq installed
✅ sqlglot installed
✅ qdrant_client installed
✅ sqlalchemy installed
✅ asyncpg installed
✅ tenacity installed
```

---

### Step 2: Database Migration
```bash
cd /opt/hiva
python3 scripts/init_state_configs_schema.py
```

**Expected Output:**
```
Connecting to database...
Creating shared_cache schema...
Creating state_configs table...
Inserting sample state configs...
✅ Schema and sample data created successfully!
   Active state configs: 3

✅ Database migration complete!
   You can now deploy the state config service.
```

---

### Step 3: Phase 1 - Groq-Only Deployment
```bash
export GROQ_API_KEY="your_actual_groq_api_key_here"
bash scripts/deploy_phase1_groq_only.sh
```

**Expected Output:**
```
======================================================================
           HIVA Phase 1 Deployment: Groq-Only LLM
======================================================================

Step 1: Pre-deployment Checks
------------------------------
✓ GROQ_API_KEY is set
✓ Virtual environment found

Step 2: Creating Backup
-----------------------
✓ Backup created at /opt/hiva/backups/20260221_164500

...

✓ Groq API test passed
  Response: HIVA Groq test successful...

======================================================================
              Phase 1 Deployment Complete!
======================================================================
```

---

### Step 4: Phases 2-5 - All Features
```bash
bash scripts/deploy_phases_2_5.sh
```

**Expected Output:**
```
======================================================================
    HIVA Phases 2-5 Deployment: Advanced Features
======================================================================

======================================================================
Phase 2: Multi-Step Reasoning Agents (LangGraph)
======================================================================
✓ LangGraph dependencies verified
✓ ReActAgent imported
✓ PPHClinicalAgent imported
✓ CustomerAgent imported
✓ All agents loaded successfully

======================================================================
Phase 3: Cross-Session Long-Term Memory
======================================================================
✓ LTM service initialized
✓ User hashing verified
✓ Long-term memory service ready

...

======================================================================
              All Features Deployed Successfully!
======================================================================
```

---

### Step 5: Verification
```bash
cd /opt/hiva/services/ai
source .venv/bin/activate
cd /opt/hiva
python3 scripts/verify_all_features.py
```

**Expected Output:**
```
======================================================================
          HIVA 7-Fix Comprehensive Verification
======================================================================

======================================================================
Fix 1: Groq-Only LLM
======================================================================
✓ GROQ_API_KEY: ************xxxx
✓ Primary model: llama-3.3-70b-versatile
✓ Fallback models: 2
✓ GroqLLMClient initialized
✓ Groq API call successful

======================================================================
Fix 2: Multi-Step Reasoning Agents
======================================================================
✓ ReActAgent created
✓ Agent processing working

...

======================================================================
Verification Summary
======================================================================
  PASS - Fix 1: Groq-Only LLM
  PASS - Fix 2: Reasoning Agents
  PASS - Fix 3: Long-Term Memory
  PASS - Fix 4: User Profiles
  PASS - Fix 5: State Configs
  PASS - Fix 6: SQL Brittleness
  PASS - Fix 7: Disambiguation

Results: 7/7 tests passed

🎉 All features verified successfully!
```

---

### Step 6: Start Service
```bash
cd /opt/hiva/services/ai
source .venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

---

## Post-Deployment Verification

### Health Check
```bash
curl http://localhost:8000/health
```

**Expected Response:**
```json
{
  "status": "healthy",
  "service": "provider-rag",
  "model": "llama-3.3-70b-versatile",
  "backend": "Groq API"
}
```

### Test Query
```bash
curl -X POST http://localhost:8000/api/v1/ask \
  -H "Content-Type: application/json" \
  -d '{"query": "What is PPH?", "session_id": "test_123"}'
```

---

## Rollback Procedures

### Phase 1 Rollback
```bash
# Restore from backup
cp /opt/hiva/backups/20260221_164500/config.py /opt/hiva/services/ai/app/core/
```

### Full Rollback
```bash
# Stop service
pkill -f uvicorn

# Restore all backed up files
cp /opt/hiva/backups/20260221_164500/*.py /opt/hiva/services/ai/app/core/
```

---

## Monitoring

### Key Metrics to Watch
```bash
# Service health
curl -s http://localhost:8000/health | jq .

# Groq API latency (check logs)
tail -f /var/log/hiva/app.log | grep "groq_latency"

# Error rates
tail -f /var/log/hiva/app.log | grep "ERROR"
```

### Prometheus Metrics (if configured)
- `groq_calls_total` - Total Groq API calls
- `reasoning_iterations` - ReAct loop iterations
- `ltm_retrieval_latency_seconds` - LTM retrieval time
- `sql_retries_total` - SQL retry count

---

## Troubleshooting

### Issue: Groq API errors
**Solution:**
- Check GROQ_API_KEY is set correctly
- Verify network connectivity to api.groq.com
- Check Groq dashboard for rate limits

### Issue: Database connection failed
**Solution:**
- Verify PostgreSQL is running: `pg_isready`
- Check POSTGRES_URL environment variable
- Ensure shared_cache schema exists

### Issue: Qdrant connection failed
**Solution:**
- Verify Qdrant is running: `curl http://localhost:6333/health`
- Check QDRANT_HOST and QDRANT_PORT settings
- Services will use fallback mode if Qdrant unavailable

### Issue: Import errors
**Solution:**
- Ensure virtual environment is activated
- Reinstall dependencies: `pip install -r requirements.txt`
- Check PYTHONPATH includes services/ai

---

## Success Criteria

- [ ] All 7 verification tests pass
- [ ] Health endpoint returns 200
- [ ] Test query returns valid response
- [ ] No critical errors in logs
- [ ] Groq API responding within 5 seconds
- [ ] Reasoning agents completing in < 3 iterations

---

**End of Checklist**
