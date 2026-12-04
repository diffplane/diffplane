-- Migration 011: Terraform State and Resources tables
-- Creates tables to store parsed Terraform states and individual resources for visualization, diffing, and audits.

CREATE TABLE IF NOT EXISTS terraform_states (
    id SERIAL PRIMARY KEY,
    workspace VARCHAR(255) NOT NULL,
    serial INTEGER NOT NULL,
    lineage VARCHAR(255) NOT NULL,
    terraform_version VARCHAR(50),
    change_id VARCHAR(255),
    raw_state TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS terraform_state_resources (
    id SERIAL PRIMARY KEY,
    state_id INTEGER NOT NULL REFERENCES terraform_states(id) ON DELETE CASCADE,
    module VARCHAR(255),
    mode VARCHAR(50) NOT NULL,
    type VARCHAR(255) NOT NULL,
    name VARCHAR(255) NOT NULL,
    provider VARCHAR(255),
    address VARCHAR(555) NOT NULL,
    index_key VARCHAR(255),
    attributes TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_tf_states_workspace ON terraform_states(workspace);
CREATE INDEX IF NOT EXISTS idx_tf_states_lineage ON terraform_states(lineage);
CREATE INDEX IF NOT EXISTS idx_tf_states_change_id ON terraform_states(change_id);
CREATE INDEX IF NOT EXISTS idx_tf_resources_state_id ON terraform_state_resources(state_id);
CREATE INDEX IF NOT EXISTS idx_tf_resources_address ON terraform_state_resources(address);
CREATE INDEX IF NOT EXISTS idx_tf_resources_type ON terraform_state_resources(type);
