-- Migration 007: GitLab CI/CD Integration
-- Creates tables for GitLab connections, projects, pipelines, and jobs

-- GitLab connection configuration
CREATE TABLE IF NOT EXISTS gitlab_connections (
    id SERIAL PRIMARY KEY,
    connection_name VARCHAR(255) UNIQUE NOT NULL,
    gitlab_url VARCHAR(500) NOT NULL,
    access_token VARCHAR(500) NOT NULL,
    webhook_secret VARCHAR(255),
    is_active BOOLEAN DEFAULT TRUE,
    connection_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_gitlab_connections_name ON gitlab_connections(connection_name);
CREATE INDEX IF NOT EXISTS idx_gitlab_connections_active ON gitlab_connections(is_active);

-- GitLab projects being monitored
CREATE TABLE IF NOT EXISTS gitlab_projects (
    id SERIAL PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES gitlab_connections(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL,
    project_name VARCHAR(255) NOT NULL,
    project_path VARCHAR(500) NOT NULL,
    web_url VARCHAR(500),
    default_branch VARCHAR(100) DEFAULT 'main',
    require_approval BOOLEAN DEFAULT FALSE,
    auto_approve_patterns JSONB DEFAULT '[]',
    project_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_gitlab_projects_connection ON gitlab_projects(connection_id);
CREATE INDEX IF NOT EXISTS idx_gitlab_projects_project_id ON gitlab_projects(project_id);
CREATE INDEX IF NOT EXISTS idx_gitlab_projects_name ON gitlab_projects(project_name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_gitlab_projects_unique ON gitlab_projects(connection_id, project_id);

-- GitLab CI/CD pipelines
CREATE TABLE IF NOT EXISTS gitlab_pipelines (
    id SERIAL PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES gitlab_projects(id) ON DELETE CASCADE,
    pipeline_id INTEGER NOT NULL,
    pipeline_iid INTEGER,
    status VARCHAR(50) NOT NULL,
    ref VARCHAR(255) NOT NULL,
    sha VARCHAR(64) NOT NULL,
    source VARCHAR(50),
    web_url VARCHAR(500),
    created_by VARCHAR(255),
    
    -- Approval gate fields
    approval_required BOOLEAN DEFAULT FALSE,
    approval_status VARCHAR(50) DEFAULT 'pending',
    approved_by VARCHAR(255),
    approved_at TIMESTAMP,
    approval_comment TEXT,
    
    -- Timing
    created_at_gitlab TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    duration INTEGER,
    
    -- Metadata
    pipeline_metadata JSONB DEFAULT '{}',
    variables JSONB DEFAULT '{}',
    
    -- Timestamps
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_gitlab_pipelines_project ON gitlab_pipelines(project_id);
CREATE INDEX IF NOT EXISTS idx_gitlab_pipelines_pipeline_id ON gitlab_pipelines(pipeline_id);
CREATE INDEX IF NOT EXISTS idx_gitlab_pipelines_status ON gitlab_pipelines(status);
CREATE INDEX IF NOT EXISTS idx_gitlab_pipelines_ref ON gitlab_pipelines(ref);
CREATE INDEX IF NOT EXISTS idx_gitlab_pipelines_sha ON gitlab_pipelines(sha);
CREATE INDEX IF NOT EXISTS idx_gitlab_pipelines_approval_status ON gitlab_pipelines(approval_status);
CREATE INDEX IF NOT EXISTS idx_gitlab_pipelines_created_at ON gitlab_pipelines(created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_gitlab_pipelines_unique ON gitlab_pipelines(project_id, pipeline_id);

-- GitLab CI/CD jobs
CREATE TABLE IF NOT EXISTS gitlab_jobs (
    id SERIAL PRIMARY KEY,
    pipeline_id INTEGER NOT NULL REFERENCES gitlab_pipelines(id) ON DELETE CASCADE,
    job_id INTEGER NOT NULL,
    job_name VARCHAR(255) NOT NULL,
    stage VARCHAR(100) NOT NULL,
    status VARCHAR(50) NOT NULL,
    ref VARCHAR(255),
    web_url VARCHAR(500),
    
    -- Job details
    allow_failure BOOLEAN DEFAULT FALSE,
    created_by VARCHAR(255),
    
    -- Timing
    created_at_gitlab TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    duration INTEGER,
    
    -- Metadata
    job_metadata JSONB DEFAULT '{}',
    artifacts JSONB DEFAULT '[]',
    
    -- Timestamps
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_gitlab_jobs_pipeline ON gitlab_jobs(pipeline_id);
CREATE INDEX IF NOT EXISTS idx_gitlab_jobs_job_id ON gitlab_jobs(job_id);
CREATE INDEX IF NOT EXISTS idx_gitlab_jobs_status ON gitlab_jobs(status);
CREATE INDEX IF NOT EXISTS idx_gitlab_jobs_stage ON gitlab_jobs(stage);
CREATE INDEX IF NOT EXISTS idx_gitlab_jobs_name ON gitlab_jobs(job_name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_gitlab_jobs_unique ON gitlab_jobs(pipeline_id, job_id);

-- Comments
COMMENT ON TABLE gitlab_connections IS 'GitLab server connections with API credentials';
COMMENT ON TABLE gitlab_projects IS 'GitLab projects being monitored for CI/CD pipelines';
COMMENT ON TABLE gitlab_pipelines IS 'GitLab CI/CD pipeline executions with approval gates';
COMMENT ON TABLE gitlab_jobs IS 'Individual jobs within GitLab CI/CD pipelines';

COMMENT ON COLUMN gitlab_pipelines.approval_required IS 'Whether this pipeline requires Diffplane approval';
COMMENT ON COLUMN gitlab_pipelines.approval_status IS 'Approval status: pending, approved, rejected, not_required';
COMMENT ON COLUMN gitlab_projects.auto_approve_patterns IS 'Branch patterns that auto-approve (e.g., ["main", "develop", "release/*"])';
