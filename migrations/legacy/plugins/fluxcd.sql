-- Migration: FluxCD Plugin Tables
-- Add tables for FluxCD GitOps integration

-- FluxCD Connections table
CREATE TABLE IF NOT EXISTS flux_connections (
    id SERIAL PRIMARY KEY,
    connection_name VARCHAR NOT NULL UNIQUE,
    cluster_name VARCHAR NOT NULL,
    api_url VARCHAR NOT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_flux_connections_name ON flux_connections(connection_name);

-- FluxCD Alerts table
CREATE TABLE IF NOT EXISTS flux_alerts (
    id SERIAL PRIMARY KEY,
    connection_name VARCHAR NOT NULL,
    kustomization_name VARCHAR,
    helmrelease_name VARCHAR,
    status VARCHAR NOT NULL, -- Ready, Failed, Reconciling
    message TEXT,
    payload JSONB DEFAULT '{}',
    received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_flux_alerts_conn ON flux_alerts(connection_name);
CREATE INDEX IF NOT EXISTS idx_flux_alerts_status ON flux_alerts(status);

COMMENT ON TABLE flux_connections IS 'FluxCD Kubernetes cluster connections and API proxies';
COMMENT ON TABLE flux_alerts IS 'FluxCD notification controller alerts and sync events';
