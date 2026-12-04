-- Migration 010: Plans table for plan ingestion feature
-- Creates the plans table to store ingested Terraform/Ansible plans

CREATE TABLE IF NOT EXISTS plans (
    id SERIAL PRIMARY KEY,
    change_id VARCHAR(255) NOT NULL,
    plan_type VARCHAR(50) NOT NULL DEFAULT 'terraform',
    plan_output TEXT NOT NULL,
    resources_added INTEGER NOT NULL DEFAULT 0,
    resources_changed INTEGER NOT NULL DEFAULT 0,
    resources_destroyed INTEGER NOT NULL DEFAULT 0,
    plan_metadata TEXT,
    ingested_by VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_plans_change_id ON plans (change_id);
CREATE INDEX IF NOT EXISTS idx_plans_created_at ON plans (created_at);
CREATE INDEX IF NOT EXISTS idx_plans_plan_type ON plans (plan_type);
