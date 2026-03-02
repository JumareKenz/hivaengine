-- HIVA MySQL Analytics Database Initialization
-- Read-only replica for Admin Chat SQL analytics
-- Contains synthetic/anonymized data for query practice

-- Create analytics database
CREATE DATABASE IF NOT EXISTS analytics CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE analytics;

-- ============================================
-- ENROLLEES (Beneficiaries)
-- ============================================

CREATE TABLE IF NOT EXISTS enrollees (
    id INT AUTO_INCREMENT PRIMARY KEY,
    enrollee_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    full_name VARCHAR(200),
    gender ENUM('M', 'F') DEFAULT NULL,
    date_of_birth DATE,
    phone VARCHAR(20),
    email VARCHAR(100),
    address TEXT,
    lga VARCHAR(100),
    ward VARCHAR(100),
    plan_type VARCHAR(50),
    status ENUM('active', 'inactive', 'suspended') DEFAULT 'active',
    registration_date DATE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    
    INDEX idx_state_code (state_code),
    INDEX idx_status (status),
    INDEX idx_registration_date (registration_date)
) ENGINE=InnoDB;

-- ============================================
-- PROVIDERS (Healthcare Facilities)
-- ============================================

CREATE TABLE IF NOT EXISTS providers (
    id INT AUTO_INCREMENT PRIMARY KEY,
    provider_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    facility_name VARCHAR(200) NOT NULL,
    facility_type ENUM('hospital', 'clinic', 'pharmacy', 'laboratory', 'other') DEFAULT 'hospital',
    address TEXT,
    lga VARCHAR(100),
    phone VARCHAR(20),
    email VARCHAR(100),
    tier_level INT DEFAULT 1,
    accreditation_status ENUM('accredited', 'pending', 'suspended') DEFAULT 'accredited',
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    
    INDEX idx_state_code (state_code),
    INDEX idx_facility_type (facility_type),
    INDEX idx_accreditation (accreditation_status)
) ENGINE=InnoDB;

-- ============================================
-- CLAIMS
-- ============================================

CREATE TABLE IF NOT EXISTS claims (
    id INT AUTO_INCREMENT PRIMARY KEY,
    claim_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    enrollee_id VARCHAR(50),
    provider_id VARCHAR(50),
    diagnosis_code VARCHAR(20),
    diagnosis_description TEXT,
    procedure_code VARCHAR(20),
    procedure_description TEXT,
    claim_amount DECIMAL(12, 2),
    approved_amount DECIMAL(12, 2),
    status ENUM('pending', 'approved', 'rejected', 'paid') DEFAULT 'pending',
    submission_date DATE,
    approval_date DATE,
    payment_date DATE,
    reviewed_by VARCHAR(100),
    rejection_reason TEXT,
    month_period VARCHAR(7), -- YYYY-MM format
    year_period INT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    
    INDEX idx_state_code (state_code),
    INDEX idx_status (status),
    INDEX idx_submission_date (submission_date),
    INDEX idx_month_period (month_period),
    INDEX idx_enrollee (enrollee_id),
    INDEX idx_provider (provider_id)
) ENGINE=InnoDB;

-- ============================================
-- VISITS (Patient Encounters)
-- ============================================

CREATE TABLE IF NOT EXISTS visits (
    id INT AUTO_INCREMENT PRIMARY KEY,
    visit_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    enrollee_id VARCHAR(50) NOT NULL,
    provider_id VARCHAR(50) NOT NULL,
    visit_date DATE NOT NULL,
    visit_type ENUM('outpatient', 'inpatient', 'emergency', 'follow_up') DEFAULT 'outpatient',
    diagnosis_code VARCHAR(20),
    diagnosis_description TEXT,
    treatment_given TEXT,
    drugs_prescribed TEXT,
    cost DECIMAL(10, 2),
    is_referred BOOLEAN DEFAULT FALSE,
    referred_to VARCHAR(100),
    month_period VARCHAR(7),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    
    INDEX idx_state_code (state_code),
    INDEX idx_visit_date (visit_date),
    INDEX idx_month_period (month_period),
    INDEX idx_enrollee (enrollee_id),
    INDEX idx_provider (provider_id)
) ENGINE=InnoDB;

-- ============================================
-- PREMIUMS (Payments)
-- ============================================

CREATE TABLE IF NOT EXISTS premiums (
    id INT AUTO_INCREMENT PRIMARY KEY,
    payment_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    enrollee_id VARCHAR(50),
    amount DECIMAL(10, 2) NOT NULL,
    payment_date DATE,
    payment_month VARCHAR(7),
    payment_year INT,
    payment_method ENUM('bank_transfer', 'cash', 'deduction', 'other') DEFAULT 'bank_transfer',
    status ENUM('paid', 'pending', 'failed') DEFAULT 'paid',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    
    INDEX idx_state_code (state_code),
    INDEX idx_payment_month (payment_month),
    INDEX idx_enrollee (enrollee_id)
) ENGINE=InnoDB;

-- ============================================
-- DRUGS (Pharmacy)
-- ============================================

CREATE TABLE IF NOT EXISTS drugs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    drug_code VARCHAR(50) UNIQUE NOT NULL,
    drug_name VARCHAR(200) NOT NULL,
    category VARCHAR(100),
    dosage_form VARCHAR(50),
    strength VARCHAR(50),
    unit_price DECIMAL(10, 2),
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    
    INDEX idx_category (category),
    INDEX idx_is_active (is_active)
) ENGINE=InnoDB;

-- ============================================
-- PRESCRIPTIONS
-- ============================================

CREATE TABLE IF NOT EXISTS prescriptions (
    id INT AUTO_INCREMENT PRIMARY KEY,
    prescription_id VARCHAR(50) UNIQUE NOT NULL,
    state_code VARCHAR(10) NOT NULL,
    visit_id VARCHAR(50),
    enrollee_id VARCHAR(50),
    provider_id VARCHAR(50),
    drug_code VARCHAR(50),
    quantity INT,
    dosage TEXT,
    cost DECIMAL(10, 2),
    prescription_date DATE,
    month_period VARCHAR(7),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    
    INDEX idx_state_code (state_code),
    INDEX idx_month_period (month_period),
    INDEX idx_enrollee (enrollee_id),
    INDEX idx_drug (drug_code)
) ENGINE=InnoDB;

-- ============================================
-- DASHBOARD SUMMARIES (Pre-aggregated)
-- ============================================

CREATE TABLE IF NOT EXISTS monthly_summaries (
    id INT AUTO_INCREMENT PRIMARY KEY,
    state_code VARCHAR(10) NOT NULL,
    month_period VARCHAR(7) NOT NULL,
    total_enrollees INT DEFAULT 0,
    active_enrollees INT DEFAULT 0,
    total_claims INT DEFAULT 0,
    approved_claims INT DEFAULT 0,
    rejected_claims INT DEFAULT 0,
    total_claim_amount DECIMAL(14, 2) DEFAULT 0,
    total_approved_amount DECIMAL(14, 2) DEFAULT 0,
    total_visits INT DEFAULT 0,
    total_premiums DECIMAL(14, 2) DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    
    UNIQUE KEY unique_state_month (state_code, month_period),
    INDEX idx_month_period (month_period)
) ENGINE=InnoDB;

-- ============================================
-- SEED DATA
-- ============================================

-- Insert sample drugs
INSERT INTO drugs (drug_code, drug_name, category, dosage_form, strength, unit_price) VALUES
('PAR500', 'Paracetamol', 'Analgesics', 'Tablet', '500mg', 50.00),
('IBU400', 'Ibuprofen', 'Analgesics', 'Tablet', '400mg', 75.00),
('AMOX500', 'Amoxicillin', 'Antibiotics', 'Capsule', '500mg', 150.00),
('MET500', 'Metformin', 'Antidiabetics', 'Tablet', '500mg', 200.00),
('ATV20', 'Atorvastatin', 'Antihyperlipidemics', 'Tablet', '20mg', 300.00),
('OM20', 'Omeprazole', 'Gastrointestinal', 'Capsule', '20mg', 120.00),
('CHL250', 'Chlorpheniramine', 'Antihistamines', 'Tablet', '4mg', 25.00),
('VITC', 'Vitamin C', 'Supplements', 'Tablet', '500mg', 40.00)
ON DUPLICATE KEY UPDATE drug_name = VALUES(drug_name);

-- Insert sample providers for each state
INSERT INTO providers (provider_id, state_code, facility_name, facility_type, lga, tier_level) VALUES
('OSU001', 'OSU', 'Osun State Hospital', 'hospital', 'Osogbo', 3),
('OSU002', 'OSU', 'Ilesa General Hospital', 'hospital', 'Ilesa', 2),
('ZAM001', 'ZAM', 'Zamfara State Hospital', 'hospital', 'Gusau', 3),
('KAN001', 'KAN', 'Murtala Mohammed Hospital', 'hospital', 'Kano Municipal', 3),
('KOG001', 'KOG', 'Kogi State Hospital', 'hospital', 'Lokoja', 3),
('KAD001', 'KAD', 'Barau Dikko Hospital', 'hospital', 'Kaduna North', 3),
('FCT001', 'FCT', 'National Hospital', 'hospital', 'Municipal', 3),
('ADA001', 'ADA', 'Adamawa State Hospital', 'hospital', 'Yola North', 3),
('SOK001', 'SOK', 'Sokoto State Hospital', 'hospital', 'Sokoto North', 3),
('RIV001', 'RIV', 'Rivers State Hospital', 'hospital', 'Port Harcourt', 3)
ON DUPLICATE KEY UPDATE facility_name = VALUES(facility_name);

-- ============================================
-- STORED PROCEDURES (for Admin Chat queries)
-- ============================================

DELIMITER //

-- Procedure: Get claims summary by state and month
CREATE PROCEDURE IF NOT EXISTS GetClaimsSummary(
    IN p_state_code VARCHAR(10),
    IN p_month VARCHAR(7)
)
BEGIN
    SELECT 
        status,
        COUNT(*) as claim_count,
        SUM(claim_amount) as total_amount,
        SUM(approved_amount) as approved_amount
    FROM claims
    WHERE state_code = p_state_code
      AND month_period = p_month
    GROUP BY status;
END //

-- Procedure: Get provider performance
CREATE PROCEDURE IF NOT EXISTS GetProviderPerformance(
    IN p_state_code VARCHAR(10),
    IN p_month VARCHAR(7)
)
BEGIN
    SELECT 
        p.facility_name,
        p.facility_type,
        COUNT(c.claim_id) as total_claims,
        SUM(c.claim_amount) as total_claimed,
        SUM(c.approved_amount) as total_approved,
        AVG(c.approved_amount / NULLIF(c.claim_amount, 0)) * 100 as approval_rate
    FROM providers p
    LEFT JOIN claims c ON p.provider_id = c.provider_id 
        AND c.month_period = p_month
    WHERE p.state_code = p_state_code
    GROUP BY p.provider_id, p.facility_name, p.facility_type
    ORDER BY total_claims DESC;
END //

-- Procedure: Get enrollee statistics
CREATE PROCEDURE IF NOT EXISTS GetEnrolleeStats(
    IN p_state_code VARCHAR(10)
)
BEGIN
    SELECT 
        status,
        gender,
        COUNT(*) as count,
        AVG(DATEDIFF(CURDATE(), date_of_birth) / 365.25) as avg_age
    FROM enrollees
    WHERE state_code = p_state_code
    GROUP BY status, gender WITH ROLLUP;
END //

DELIMITER ;

-- ============================================
-- VIEWS (Convenience for common queries)
-- ============================================

-- View: Recent claims with details
CREATE OR REPLACE VIEW recent_claims_view AS
SELECT 
    c.claim_id,
    c.state_code,
    c.submission_date,
    c.claim_amount,
    c.status,
    e.full_name as enrollee_name,
    p.facility_name as provider_name
FROM claims c
LEFT JOIN enrollees e ON c.enrollee_id = e.enrollee_id
LEFT JOIN providers p ON c.provider_id = p.provider_id
WHERE c.submission_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY);

-- View: Monthly performance by state
CREATE OR REPLACE VIEW monthly_performance_view AS
SELECT 
    state_code,
    month_period,
    total_claims,
    approved_claims,
    rejected_claims,
    total_claim_amount,
    total_approved_amount,
    ROUND(approved_claims / NULLIF(total_claims, 0) * 100, 2) as approval_rate
FROM monthly_summaries
ORDER BY month_period DESC, state_code;

-- ============================================
-- READ-ONLY CONFIGURATION
-- ============================================

-- Create read-only user for Admin Chat
CREATE USER IF NOT EXISTS 'hiva_readonly'@'%' IDENTIFIED BY 'hiva_readonly_password';

-- Grant SELECT privileges only
GRANT SELECT ON analytics.* TO 'hiva_readonly'@'%';
GRANT EXECUTE ON PROCEDURE analytics.GetClaimsSummary TO 'hiva_readonly'@'%';
GRANT EXECUTE ON PROCEDURE analytics.GetProviderPerformance TO 'hiva_readonly'@'%';
GRANT EXECUTE ON PROCEDURE analytics.GetEnrolleeStats TO 'hiva_readonly'@'%';

FLUSH PRIVILEGES;

-- Note: For production, the actual database should be set to read-only mode
-- SET GLOBAL read_only = 1;
