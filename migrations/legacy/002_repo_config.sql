-- Repository configuration for GitLab MR monitoring
CREATE TABLE IF NOT EXISTS repository_configs (
    id SERIAL PRIMARY KEY,
    gitlab_project_id BIGINT NOT NULL UNIQUE,
    project_url TEXT NOT NULL,
    project_name TEXT NOT NULL,
    
    -- Monitoring configuration
    enabled BOOLEAN DEFAULT true,
    target_branches TEXT[] DEFAULT ARRAY['main', 'master', 'production'],
    plan_job_patterns TEXT[] DEFAULT ARRAY['tofu-plan', 'terraform-plan', 'plan'],
    poll_interval_seconds INTEGER DEFAULT 300,
    
    -- Plan extraction settings
    artifact_path TEXT DEFAULT 'plan.json',
    extract_from_logs BOOLEAN DEFAULT false,
    
    -- MR filtering
    required_labels TEXT[],
    ignore_draft BOOLEAN DEFAULT true,
    
    -- Metadata
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW(),
    created_by TEXT,
    config_source TEXT DEFAULT 'file',
    
    -- Audit trail
    config_version INTEGER DEFAULT 1,
    last_poll_at TIMESTAMP,
    last_poll_status TEXT
);

-- Track merge request processing state
CREATE TABLE IF NOT EXISTS merge_request_tracking (
    id SERIAL PRIMARY KEY,
    repo_config_id INTEGER REFERENCES repository_configs(id) ON DELETE CASCADE,
    gitlab_project_id BIGINT NOT NULL,
    mr_iid INTEGER NOT NULL,
    mr_id BIGINT NOT NULL,
    
    -- MR details
    title TEXT NOT NULL,
    source_branch TEXT NOT NULL,
    target_branch TEXT NOT NULL,
    author TEXT NOT NULL,
    state TEXT NOT NULL, -- opened, merged, closed
    web_url TEXT,
    
    -- Pipeline tracking
    latest_pipeline_id BIGINT,
    pipeline_status TEXT, -- pending, running, success, failed
    pipeline_web_url TEXT,
    
    -- Plan job tracking
    plan_job_id BIGINT,
    plan_job_name TEXT,
    plan_job_status TEXT,
    plan_extracted BOOLEAN DEFAULT false,
    plan_extraction_error TEXT,
    
    -- Change record linkage
    change_id TEXT REFERENCES changes(id) ON DELETE SET NULL,
    
    -- Timestamps
    first_seen_at TIMESTAMP DEFAULT NOW(),
    last_updated_at TIMESTAMP DEFAULT NOW(),
    pipeline_completed_at TIMESTAMP,
    plan_extracted_at TIMESTAMP,
    
    UNIQUE(gitlab_project_id, mr_iid)
);

-- Indexes for efficient queries
CREATE INDEX IF NOT EXISTS idx_repo_configs_enabled ON repository_configs(enabled) WHERE enabled = true;
CREATE INDEX IF NOT EXISTS idx_repo_configs_poll ON repository_configs(last_poll_at, enabled) WHERE enabled = true;
CREATE INDEX IF NOT EXISTS idx_mr_tracking_state ON merge_request_tracking(state, pipeline_status);
CREATE INDEX IF NOT EXISTS idx_mr_tracking_repo ON merge_request_tracking(repo_config_id, state);
CREATE INDEX IF NOT EXISTS idx_mr_tracking_plan ON merge_request_tracking(plan_extracted) WHERE plan_extracted = false;

-- Update timestamp trigger
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ language 'plpgsql';

CREATE OR REPLACE TRIGGER update_repo_config_updated_at BEFORE UPDATE ON repository_configs
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE OR REPLACE TRIGGER update_mr_tracking_updated_at BEFORE UPDATE ON merge_request_tracking
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
