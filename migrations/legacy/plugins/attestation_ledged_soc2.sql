-- Migration: Attestation_Ledged_SOC2 Plugin Tables
-- Add tables for SOC2 compliance tracking and signed attestations ledger

-- SOC2 Controls table
CREATE TABLE IF NOT EXISTS soc2_controls (
    id SERIAL PRIMARY KEY,
    control_code VARCHAR NOT NULL UNIQUE,
    title VARCHAR NOT NULL,
    description TEXT,
    category VARCHAR NOT NULL, -- Security, Availability, etc.
    status VARCHAR DEFAULT 'pending_evidence', -- satisfied, failing, pending_evidence
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_soc2_controls_code ON soc2_controls(control_code);
CREATE INDEX IF NOT EXISTS idx_soc2_controls_status ON soc2_controls(status);

-- SOC2 Evidence table
CREATE TABLE IF NOT EXISTS soc2_evidence (
    id SERIAL PRIMARY KEY,
    control_code VARCHAR NOT NULL,
    source_type VARCHAR NOT NULL, -- terraform, gitlab, manual, etc.
    source_id VARCHAR NOT NULL,
    evidence_signature VARCHAR NOT NULL, -- SHA-256 hash of the evidence
    status VARCHAR DEFAULT 'pending_review', -- approved, pending_review, rejected
    details JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_soc2_evidence_code ON soc2_evidence(control_code);
CREATE INDEX IF NOT EXISTS idx_soc2_evidence_status ON soc2_evidence(status);

-- SOC2 Attestations table (immutable signed ledger)
CREATE TABLE IF NOT EXISTS soc2_attestations (
    id SERIAL PRIMARY KEY,
    control_code VARCHAR NOT NULL,
    attestation_hash VARCHAR NOT NULL UNIQUE,
    signed_by VARCHAR NOT NULL,
    signed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    payload JSONB DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_soc2_attestations_code ON soc2_attestations(control_code);

COMMENT ON TABLE soc2_controls IS 'SOC2 Trust Services Criteria control definitions';
COMMENT ON TABLE soc2_evidence IS 'Compliance evidence uploads and automated task outputs';
COMMENT ON TABLE soc2_attestations IS 'Cryptographically signed audit attestations ledger';
