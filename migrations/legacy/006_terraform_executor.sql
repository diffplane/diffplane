-- Migration 006: Terraform Executor Plugin Tables
-- Add tables for Terraform Executor plugin

-- Terraform Executors table
CREATE TABLE IF NOT EXISTS terraform_executors (
    id SERIAL PRIMARY KEY,
    executor_id VARCHAR NOT NULL UNIQUE,
    executor_name VARCHAR NOT NULL,
    address VARCHAR NOT NULL,
    status VARCHAR DEFAULT 'inactive',
    executor_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_terraform_executors_executor_id ON terraform_executors(executor_id);
CREATE INDEX IF NOT EXISTS idx_terraform_executors_status ON terraform_executors(status);

-- Terraform Executions table
CREATE TABLE IF NOT EXISTS terraform_executions (
    id SERIAL PRIMARY KEY,
    execution_id VARCHAR NOT NULL UNIQUE,
    executor_id VARCHAR NOT NULL,
    change_id VARCHAR,
    command VARCHAR NOT NULL,
    workspace VARCHAR,
    status VARCHAR DEFAULT 'pending',
    output TEXT,
    execution_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_terraform_executions_execution_id ON terraform_executions(execution_id);
CREATE INDEX IF NOT EXISTS idx_terraform_executions_executor_id ON terraform_executions(executor_id);
CREATE INDEX IF NOT EXISTS idx_terraform_executions_status ON terraform_executions(status);
CREATE INDEX IF NOT EXISTS idx_terraform_executions_change_id ON terraform_executions(change_id);

COMMENT ON TABLE terraform_executors IS 'Terraform executor nodes for infrastructure-as-code deployments';
COMMENT ON TABLE terraform_executions IS 'Terraform execution records (plan, apply, destroy)';
