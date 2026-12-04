-- Audit Log Table
-- Tracks all actions performed in Diffplane for compliance and security

CREATE TABLE IF NOT EXISTS audit_log (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actor VARCHAR(255) NOT NULL,
    actor_role VARCHAR(50),
    action VARCHAR(100) NOT NULL,
    resource_type VARCHAR(100),
    resource_id VARCHAR(255),
    status VARCHAR(50) NOT NULL,
    details JSONB,
    remote_ip VARCHAR(45),
    user_agent TEXT,
    session_id VARCHAR(255),
    request_id VARCHAR(255)
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_log(actor);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action);
CREATE INDEX IF NOT EXISTS idx_audit_resource ON audit_log(resource_type, resource_id);
CREATE INDEX IF NOT EXISTS idx_audit_status ON audit_log(status);

-- Webhook Events Table (for replay protection)
CREATE TABLE IF NOT EXISTS webhook_events (
    id VARCHAR(255) PRIMARY KEY,
    source VARCHAR(100) NOT NULL,
    event_type VARCHAR(100) NOT NULL,
    signature VARCHAR(128) UNIQUE NOT NULL,
    received_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    remote_timestamp TIMESTAMP,
    remote_ip VARCHAR(45),
    headers TEXT
);

CREATE INDEX IF NOT EXISTS idx_webhook_source_signature ON webhook_events(source, signature);
CREATE INDEX IF NOT EXISTS idx_webhook_received_at ON webhook_events(received_at DESC);

COMMENT ON TABLE audit_log IS 'Immutable audit trail of all system actions';
COMMENT ON TABLE webhook_events IS 'Webhook event tracking for replay protection and deduplication';
