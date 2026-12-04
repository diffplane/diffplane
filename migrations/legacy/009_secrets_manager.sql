-- Migration 009: Secrets Management
-- Creates tables for secret backends, discovered secrets, and rotation history

-- Secret manager backend configurations
CREATE TABLE IF NOT EXISTS secret_backends (
    id SERIAL PRIMARY KEY,
    backend_name VARCHAR(255) UNIQUE NOT NULL,
    backend_type VARCHAR(50) NOT NULL,
    config JSONB NOT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    backend_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT valid_backend_type CHECK (backend_type IN ('vault', 'aws', 'azure', 'gcp'))
);

CREATE INDEX IF NOT EXISTS idx_secret_backends_name ON secret_backends(backend_name);
CREATE INDEX IF NOT EXISTS idx_secret_backends_type ON secret_backends(backend_type);
CREATE INDEX IF NOT EXISTS idx_secret_backends_active ON secret_backends(is_active);

-- Discovered secrets from IaC (Helm, Terraform)
CREATE TABLE IF NOT EXISTS discovered_secrets (
    id SERIAL PRIMARY KEY,
    secret_type VARCHAR(50) NOT NULL,
    secret_path VARCHAR(500) NOT NULL,
    secret_key VARCHAR(255),
    source_type VARCHAR(50) NOT NULL,
    source_file VARCHAR(500),
    line_number INTEGER,
    context TEXT,
    backend_id INTEGER REFERENCES secret_backends(id) ON DELETE SET NULL,
    last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    discovery_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT valid_secret_type CHECK (secret_type IN ('vault', 'aws', 'azure', 'gcp', 'k8s')),
    CONSTRAINT valid_source_type CHECK (source_type IN ('helm', 'terraform', 'ansible', 'other'))
);

CREATE INDEX IF NOT EXISTS idx_discovered_secrets_type ON discovered_secrets(secret_type);
CREATE INDEX IF NOT EXISTS idx_discovered_secrets_path ON discovered_secrets(secret_path);
CREATE INDEX IF NOT EXISTS idx_discovered_secrets_source ON discovered_secrets(source_type);
CREATE INDEX IF NOT EXISTS idx_discovered_secrets_backend ON discovered_secrets(backend_id);
CREATE INDEX IF NOT EXISTS idx_discovered_secrets_last_seen ON discovered_secrets(last_seen_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_discovered_secrets_unique ON discovered_secrets(secret_type, secret_path, source_type, COALESCE(source_file, ''));

-- Secret rotation history
CREATE TABLE IF NOT EXISTS secret_rotations (
    id SERIAL PRIMARY KEY,
    backend_id INTEGER NOT NULL REFERENCES secret_backends(id) ON DELETE CASCADE,
    secret_path VARCHAR(500) NOT NULL,
    rotation_type VARCHAR(50) DEFAULT 'manual',
    rotated_by VARCHAR(255),
    success BOOLEAN DEFAULT TRUE,
    error_message TEXT,
    rotation_metadata JSONB DEFAULT '{}',
    rotated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT valid_rotation_type CHECK (rotation_type IN ('manual', 'scheduled', 'auto', 'bulk'))
);

CREATE INDEX IF NOT EXISTS idx_secret_rotations_backend ON secret_rotations(backend_id);
CREATE INDEX IF NOT EXISTS idx_secret_rotations_path ON secret_rotations(secret_path);
CREATE INDEX IF NOT EXISTS idx_secret_rotations_success ON secret_rotations(success);
CREATE INDEX IF NOT EXISTS idx_secret_rotations_rotated_at ON secret_rotations(rotated_at DESC);
CREATE INDEX IF NOT EXISTS idx_secret_rotations_type ON secret_rotations(rotation_type);

-- Comments
COMMENT ON TABLE secret_backends IS 'Secret manager backend configurations (Vault, AWS, Azure, GCP)';
COMMENT ON TABLE discovered_secrets IS 'Secrets discovered from IaC code (Helm charts, Terraform)';
COMMENT ON TABLE secret_rotations IS 'Secret rotation history and audit trail';

COMMENT ON COLUMN secret_backends.config IS 'Backend connection configuration (should be encrypted in production)';
COMMENT ON COLUMN secret_backends.backend_type IS 'Type of secret backend: vault, aws, azure, gcp';

COMMENT ON COLUMN discovered_secrets.secret_type IS 'Type of secret reference found in code';
COMMENT ON COLUMN discovered_secrets.secret_path IS 'Path/identifier of the secret';
COMMENT ON COLUMN discovered_secrets.source_type IS 'Where the secret was discovered: helm, terraform, ansible';
COMMENT ON COLUMN discovered_secrets.backend_id IS 'Linked secret backend (if configured)';
COMMENT ON COLUMN discovered_secrets.last_seen_at IS 'Last time this secret reference was seen during scanning';

COMMENT ON COLUMN secret_rotations.rotation_type IS 'Type of rotation: manual, scheduled, auto, bulk';
COMMENT ON COLUMN secret_rotations.success IS 'Whether the rotation succeeded';
COMMENT ON COLUMN secret_rotations.rotation_metadata IS 'Metadata from rotation (version, timestamp, etc.) - does NOT contain secret value';
