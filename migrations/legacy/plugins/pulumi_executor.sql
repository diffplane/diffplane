-- Migration: Pulumi Executor Plugin Tables
-- Add tables for Pulumi Executor plugin

-- Pulumi Executors table
CREATE TABLE IF NOT EXISTS pulumi_executors (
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

CREATE INDEX IF NOT EXISTS idx_pulumi_executors_executor_id ON pulumi_executors(executor_id);
CREATE INDEX IF NOT EXISTS idx_pulumi_executors_status ON pulumi_executors(status);

-- Pulumi Executions table
CREATE TABLE IF NOT EXISTS pulumi_executions (
    id SERIAL PRIMARY KEY,
    execution_id VARCHAR NOT NULL UNIQUE,
    executor_id VARCHAR NOT NULL,
    change_id VARCHAR,
    command VARCHAR NOT NULL, -- preview, up, destroy
    stack VARCHAR,
    status VARCHAR DEFAULT 'pending',
    output TEXT,
    execution_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_pulumi_executions_execution_id ON pulumi_executions(execution_id);
CREATE INDEX IF NOT EXISTS idx_pulumi_executions_executor_id ON pulumi_executions(executor_id);
CREATE INDEX IF NOT EXISTS idx_pulumi_executions_status ON pulumi_executions(status);
CREATE INDEX IF NOT EXISTS idx_pulumi_executions_change_id ON pulumi_executions(change_id);

COMMENT ON TABLE pulumi_executors IS 'Pulumi executor nodes for infrastructure-as-code deployments';
COMMENT ON TABLE pulumi_executions IS 'Pulumi execution records (preview, up, destroy)';
