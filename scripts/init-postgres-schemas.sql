-- HIVA PostgreSQL Schema Initialization
-- Creates separate schemas for DCAL (claims_automation) and Chatbot Platform
-- Shared cache schema for cross-service data

-- ============================================
-- CREATE SCHEMAS
-- ============================================

CREATE SCHEMA IF NOT EXISTS dcal_claims;
CREATE SCHEMA IF NOT EXISTS chatbot_platform;
CREATE SCHEMA IF NOT EXISTS shared_cache;

-- Set default search path for convenience
ALTER DATABASE hiva_shared SET search_path TO dcal_claims, chatbot_platform, shared_cache, public;

-- ============================================
-- DCAL CLAIMS SCHEMA (claims_automation service)
-- ============================================

-- Claims table
CREATE TABLE IF NOT EXISTS dcal_claims.claims (
    id SERIAL PRIMARY KEY,
    claim_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    provider_id VARCHAR(50),
    enrollee_id VARCHAR(50),
    diagnosis_codes TEXT[],
    procedure_codes TEXT[],
    amount DECIMAL(12, 2),
    status VARCHAR(20) DEFAULT 'pending',
    submitted_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    processed_at TIMESTAMP WITH TIME ZONE,
    processed_by VARCHAR(50),
    ai_decision VARCHAR(20),
    ai_confidence DECIMAL(3, 2),
    ai_reasoning TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Claims audit log
CREATE TABLE IF NOT EXISTS dcal_claims.claim_audit_log (
    id SERIAL PRIMARY KEY,
    claim_id VARCHAR(50) NOT NULL,
    action VARCHAR(50) NOT NULL,
    performed_by VARCHAR(50) NOT NULL,
    old_values JSONB,
    new_values JSONB,
    performed_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- State configuration
CREATE TABLE IF NOT EXISTS dcal_claims.state_configs (
    id SERIAL PRIMARY KEY,
    state_code VARCHAR(10) UNIQUE NOT NULL,
    state_name VARCHAR(100) NOT NULL,
    groq_api_key_encrypted TEXT,
    telegram_group_id VARCHAR(50),
    monthly_budget_limit DECIMAL(12, 2),
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Budget tracking
CREATE TABLE IF NOT EXISTS dcal_claims.budget_usage (
    id SERIAL PRIMARY KEY,
    state_code VARCHAR(10) NOT NULL,
    month VARCHAR(7) NOT NULL, -- YYYY-MM format
    groq_cost DECIMAL(12, 4) DEFAULT 0,
    api_calls INTEGER DEFAULT 0,
    tokens_input INTEGER DEFAULT 0,
    tokens_output INTEGER DEFAULT 0,
    UNIQUE(state_code, month)
);

-- Create indexes for DCAL
CREATE INDEX IF NOT EXISTS idx_claims_state ON dcal_claims.claims(state_code);
CREATE INDEX IF NOT EXISTS idx_claims_status ON dcal_claims.claims(status);
CREATE INDEX IF NOT EXISTS idx_claims_submitted ON dcal_claims.claims(submitted_at);
CREATE INDEX IF NOT EXISTS idx_audit_claim ON dcal_claims.claim_audit_log(claim_id);

-- ============================================
-- CHATBOT PLATFORM SCHEMA
-- ============================================

-- Organizations
CREATE TABLE IF NOT EXISTS chatbot_platform.organizations (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    slug VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10),
    settings JSONB DEFAULT '{}',
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- API Keys
CREATE TABLE IF NOT EXISTS chatbot_platform.api_keys (
    id SERIAL PRIMARY KEY,
    organization_id INTEGER REFERENCES chatbot_platform.organizations(id),
    key_hash VARCHAR(64) UNIQUE NOT NULL,
    key_prefix VARCHAR(10) NOT NULL,
    name VARCHAR(100),
    is_active BOOLEAN DEFAULT TRUE,
    expires_at TIMESTAMP WITH TIME ZONE,
    last_used_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Conversations
CREATE TABLE IF NOT EXISTS chatbot_platform.conversations (
    id SERIAL PRIMARY KEY,
    organization_id INTEGER REFERENCES chatbot_platform.organizations(id),
    session_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(100),
    state_code VARCHAR(10),
    messages JSONB DEFAULT '[]',
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Billing records
CREATE TABLE IF NOT EXISTS chatbot_platform.billing_records (
    id SERIAL PRIMARY KEY,
    organization_id INTEGER REFERENCES chatbot_platform.organizations(id),
    month VARCHAR(7) NOT NULL,
    api_calls INTEGER DEFAULT 0,
    tokens_input INTEGER DEFAULT 0,
    tokens_output INTEGER DEFAULT 0,
    cost DECIMAL(12, 4) DEFAULT 0,
    UNIQUE(organization_id, month)
);

-- Create indexes for Chatbot Platform
CREATE INDEX IF NOT EXISTS idx_api_keys_hash ON chatbot_platform.api_keys(key_hash);
CREATE INDEX IF NOT EXISTS idx_api_keys_org ON chatbot_platform.api_keys(organization_id);
CREATE INDEX IF NOT EXISTS idx_conversations_session ON chatbot_platform.conversations(session_id);
CREATE INDEX IF NOT EXISTS idx_conversations_org ON chatbot_platform.conversations(organization_id);

-- ============================================
-- SHARED CACHE SCHEMA
-- ============================================

-- Session storage (fallback when Redis unavailable)
CREATE TABLE IF NOT EXISTS shared_cache.sessions (
    id VARCHAR(100) PRIMARY KEY,
    data JSONB NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Query cache (for long-term cache of expensive queries)
CREATE TABLE IF NOT EXISTS shared_cache.query_cache (
    id SERIAL PRIMARY KEY,
    cache_key VARCHAR(255) UNIQUE NOT NULL,
    state_code VARCHAR(10),
    query_hash VARCHAR(64) NOT NULL,
    result_data JSONB NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    hit_count INTEGER DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Audit log (centralized for compliance)
CREATE TABLE IF NOT EXISTS shared_cache.audit_log (
    id SERIAL PRIMARY KEY,
    service_name VARCHAR(50) NOT NULL,
    user_id VARCHAR(100),
    action VARCHAR(100) NOT NULL,
    resource_type VARCHAR(50),
    resource_id VARCHAR(100),
    state_code VARCHAR(10),
    request_data JSONB,
    response_status INTEGER,
    ip_address INET,
    user_agent TEXT,
    trace_id VARCHAR(50),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Create indexes for shared cache
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON shared_cache.sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_query_cache_key ON shared_cache.query_cache(cache_key);
CREATE INDEX IF NOT EXISTS idx_query_cache_expires ON shared_cache.query_cache(expires_at);
CREATE INDEX IF NOT EXISTS idx_audit_service ON shared_cache.audit_log(service_name);
CREATE INDEX IF NOT EXISTS idx_audit_created ON shared_cache.audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_trace ON shared_cache.audit_log(trace_id);

-- ============================================
-- SEED DATA
-- ============================================

-- Insert state configurations for Nigerian states
INSERT INTO dcal_claims.state_configs (state_code, state_name, is_active) VALUES
('OSU', 'Osun State', TRUE),
('ZAM', 'Zamfara State', TRUE),
('KAN', 'Kano State', TRUE),
('KOG', 'Kogi State', TRUE),
('KAD', 'Kaduna State', TRUE),
('FCT', 'Federal Capital Territory', TRUE),
('ADA', 'Adamawa State', TRUE),
('SOK', 'Sokoto State', TRUE),
('RIV', 'Rivers State', TRUE)
ON CONFLICT (state_code) DO NOTHING;

-- Insert default organization for development
INSERT INTO chatbot_platform.organizations (name, slug, state_code, is_active) VALUES
('HIVA Development', 'hiva-dev', 'OSU', TRUE)
ON CONFLICT (slug) DO NOTHING;

-- ============================================
-- FUNCTIONS & TRIGGERS
-- ============================================

-- Auto-update updated_at timestamp
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ language 'plpgsql';

-- Apply trigger to tables with updated_at
DROP TRIGGER IF EXISTS update_claims_updated_at ON dcal_claims.claims;
CREATE TRIGGER update_claims_updated_at
    BEFORE UPDATE ON dcal_claims.claims
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_orgs_updated_at ON chatbot_platform.organizations;
CREATE TRIGGER update_orgs_updated_at
    BEFORE UPDATE ON chatbot_platform.organizations
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

DROP TRIGGER IF EXISTS update_conversations_updated_at ON chatbot_platform.conversations;
CREATE TRIGGER update_conversations_updated_at
    BEFORE UPDATE ON chatbot_platform.conversations
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Cleanup expired sessions (can be called by cron)
CREATE OR REPLACE FUNCTION cleanup_expired_sessions()
RETURNS INTEGER AS $$
DECLARE
    deleted_count INTEGER;
BEGIN
    DELETE FROM shared_cache.sessions WHERE expires_at < NOW();
    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    
    DELETE FROM shared_cache.query_cache WHERE expires_at < NOW();
    GET DIAGNOSTICS deleted_count = deleted_count + ROW_COUNT;
    
    RETURN deleted_count;
END;
$$ language 'plpgsql';

-- ============================================
-- PERMISSIONS (for additional security)
-- ============================================

-- Create read-only role for reporting
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hiva_readonly') THEN
        CREATE ROLE hiva_readonly WITH LOGIN PASSWORD 'hiva_readonly_password';
    END IF;
END
$$;

-- Grant read-only access
GRANT USAGE ON SCHEMA dcal_claims TO hiva_readonly;
GRANT USAGE ON SCHEMA chatbot_platform TO hiva_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA dcal_claims TO hiva_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA chatbot_platform TO hiva_readonly;

-- Ensure future tables get permissions
ALTER DEFAULT PRIVILEGES IN SCHEMA dcal_claims GRANT SELECT ON TABLES TO hiva_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA chatbot_platform GRANT SELECT ON TABLES TO hiva_readonly;

-- ============================================
-- ENABLE EXTENSIONS
-- ============================================

-- Enable pgvector for embeddings (if needed for chatbot platform)
CREATE EXTENSION IF NOT EXISTS vector;

-- Enable UUID extension
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- Enable pg_stat_statements for query performance monitoring
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

COMMENT ON SCHEMA dcal_claims IS 'Claims Automation (DCAL) data - claims processing and state management';
COMMENT ON SCHEMA chatbot_platform IS 'Chatbot Platform data - organizations, conversations, billing';
COMMENT ON SCHEMA shared_cache IS 'Shared cache and audit data across all services';
