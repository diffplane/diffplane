-- Migration 004: Receptor node management
-- Create table for managing Receptor nodes per datacenter

CREATE TABLE IF NOT EXISTS receptor_nodes (
    id SERIAL PRIMARY KEY,
    node_id VARCHAR(255) NOT NULL UNIQUE,
    node_name VARCHAR(255) NOT NULL,
    datacenter VARCHAR(100) NOT NULL,
    address VARCHAR(255) NOT NULL,
    status VARCHAR(50) DEFAULT 'unknown',
    capabilities TEXT[],
    node_metadata JSONB,
    last_seen_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_receptor_nodes_datacenter ON receptor_nodes(datacenter);
CREATE INDEX IF NOT EXISTS idx_receptor_nodes_status ON receptor_nodes(status);
CREATE INDEX IF NOT EXISTS idx_receptor_nodes_node_id ON receptor_nodes(node_id);

-- Add datacenter and target_node_id to deployments table
ALTER TABLE deployments ADD COLUMN IF NOT EXISTS datacenter VARCHAR(100);
ALTER TABLE deployments ADD COLUMN IF NOT EXISTS target_node_id VARCHAR(255);

COMMENT ON TABLE receptor_nodes IS 'Receptor mesh network nodes organized by datacenter for distributed Ansible execution';
COMMENT ON COLUMN receptor_nodes.node_id IS 'Unique Receptor node identifier';
COMMENT ON COLUMN receptor_nodes.datacenter IS 'Datacenter or region where this node is located';
COMMENT ON COLUMN receptor_nodes.address IS 'Network address for receptorctl connection (e.g., node01.dc1.example.com:8888)';
COMMENT ON COLUMN receptor_nodes.status IS 'Node status: active, inactive, unreachable, unknown';
COMMENT ON COLUMN receptor_nodes.capabilities IS 'Array of capabilities this node supports (e.g., ansible, terraform, custom-scripts)';
COMMENT ON COLUMN receptor_nodes.node_metadata IS 'Additional metadata like tags, owner, environment, etc.';
