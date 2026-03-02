-- PostgreSQL Schema for HIVA State Configs
-- Run this in your PostgreSQL database

-- Create schema
CREATE SCHEMA IF NOT EXISTS shared_cache;

-- Create state_configs table
CREATE TABLE IF NOT EXISTS shared_cache.state_configs (
    state_code VARCHAR(10) PRIMARY KEY,
    kb_id VARCHAR(50) NOT NULL,
    kb_name VARCHAR(100) NOT NULL,
    greeting_message VARCHAR(500),
    custom_instructions VARCHAR(2000),
    allowed_topics JSONB DEFAULT '[]'::jsonb,
    contact_info VARCHAR(200),
    min_evidence_score VARCHAR(10) DEFAULT '0.3',
    min_evidence_count INTEGER DEFAULT 1,
    feature_flags JSONB DEFAULT '{}'::jsonb,
    is_active BOOLEAN DEFAULT true,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_by VARCHAR(100),
    version INTEGER DEFAULT 1
);

-- Create index for active lookups
CREATE INDEX IF NOT EXISTS idx_state_configs_active 
ON shared_cache.state_configs (state_code, is_active);

-- Insert sample configs
INSERT INTO shared_cache.state_configs 
(state_code, kb_id, kb_name, greeting_message, contact_info, updated_by)
VALUES 
    ('osun', 'osun_kb', 'Osun Health Insurance Scheme', 'Hello! Welcome to Osun Health Insurance.', 'oshia@osun.gov.ng', 'migration'),
    ('zamfara', 'zamfara_kb', 'Zamfara Health Insurance', 'Welcome to Zamfara Health Insurance Agency.', 'zamchema@zamfara.gov.ng', 'migration'),
    ('kano', 'kano_kb', 'Kano State Health', 'Hello! I am HIVA, your Kano health assistant.', 'kschema@kano.gov.ng', 'migration'),
    ('kogi', 'kogi_kb', 'Kogi State Health Insurance', 'Welcome to KOGI SHIA. How can I help?', 'kgshia@kogi.gov.ng', 'migration'),
    ('kaduna', 'kaduna_kb', 'Kaduna State Health', 'Hello! Welcome to Kaduna Health Insurance.', 'kadchma@kaduna.gov.ng', 'migration')
ON CONFLICT (state_code) DO UPDATE SET
    kb_id = EXCLUDED.kb_id,
    kb_name = EXCLUDED.kb_name,
    greeting_message = EXCLUDED.greeting_message,
    contact_info = EXCLUDED.contact_info,
    updated_by = EXCLUDED.updated_by,
    updated_at = CURRENT_TIMESTAMP,
    version = shared_cache.state_configs.version + 1;

-- Verify
SELECT state_code, kb_name, is_active FROM shared_cache.state_configs WHERE is_active = true;
