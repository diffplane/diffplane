-- Migration 003: Add deployment tracking for Ansible execution via Receptor
-- This tracks deployment jobs triggered from Diffplane

CREATE TABLE IF NOT EXISTS deployments (
    id SERIAL PRIMARY KEY,
    deployment_id VARCHAR(255) UNIQUE NOT NULL,
    change_id VARCHAR(255) NOT NULL,
    merge_request_iid INTEGER,
    project_id INTEGER,
    environment VARCHAR(100) NOT NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'pending',
    receptor_job_id VARCHAR(255),
    playbook_name VARCHAR(255),
    inventory VARCHAR(255),
    extra_vars JSONB,
    triggered_by VARCHAR(255) NOT NULL,
    triggered_at TIMESTAMP NOT NULL DEFAULT NOW(),
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    log_data TEXT,
    error_message TEXT,
    result_summary JSONB,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_deployments_change_id ON deployments(change_id);
CREATE INDEX IF NOT EXISTS idx_deployments_status ON deployments(status);
CREATE INDEX IF NOT EXISTS idx_deployments_triggered_at ON deployments(triggered_at DESC);
CREATE INDEX IF NOT EXISTS idx_deployments_receptor_job_id ON deployments(receptor_job_id);

-- Add deployment reference to changes table
ALTER TABLE changes ADD COLUMN IF NOT EXISTS last_deployment_id VARCHAR(255);
ALTER TABLE changes ADD COLUMN IF NOT EXISTS deployment_status VARCHAR(50);
