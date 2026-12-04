-- Migration: Renovate Plugin Tables
-- Add tables for Renovate webhook integrations

-- Renovate Connections table
CREATE TABLE IF NOT EXISTS renovate_connections (
    id SERIAL PRIMARY KEY,
    connection_name VARCHAR NOT NULL UNIQUE,
    repository VARCHAR NOT NULL,
    webhook_secret VARCHAR,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_renovate_connections_name ON renovate_connections(connection_name);

-- Renovate Updates table
CREATE TABLE IF NOT EXISTS renovate_updates (
    id SERIAL PRIMARY KEY,
    connection_name VARCHAR NOT NULL,
    repository VARCHAR NOT NULL,
    dependency_name VARCHAR NOT NULL,
    update_type VARCHAR NOT NULL, -- major, minor, patch
    old_version VARCHAR,
    new_version VARCHAR,
    pr_number INTEGER,
    status VARCHAR DEFAULT 'pending', -- pending, approved, rejected, applied
    payload JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_renovate_updates_conn ON renovate_updates(connection_name);
CREATE INDEX IF NOT EXISTS idx_renovate_updates_status ON renovate_updates(status);
CREATE INDEX IF NOT EXISTS idx_renovate_updates_dep ON renovate_updates(dependency_name);

COMMENT ON TABLE renovate_connections IS 'Renovate repository webhook connections';
COMMENT ON TABLE renovate_updates IS 'Renovate dependency updates tracked by Diffplane';
