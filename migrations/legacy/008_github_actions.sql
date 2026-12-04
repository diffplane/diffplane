-- Migration 008: GitHub Actions Integration
-- Creates tables for GitHub connections, repositories, workflow runs, and jobs

-- GitHub connection configuration
CREATE TABLE IF NOT EXISTS github_connections (
    id SERIAL PRIMARY KEY,
    connection_name VARCHAR(255) UNIQUE NOT NULL,
    github_url VARCHAR(500) NOT NULL DEFAULT 'https://api.github.com',
    access_token VARCHAR(500) NOT NULL,
    webhook_secret VARCHAR(255),
    is_active BOOLEAN DEFAULT TRUE,
    connection_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_github_connections_name ON github_connections(connection_name);
CREATE INDEX IF NOT EXISTS idx_github_connections_active ON github_connections(is_active);

-- GitHub repositories being monitored
CREATE TABLE IF NOT EXISTS github_repositories (
    id SERIAL PRIMARY KEY,
    connection_id INTEGER NOT NULL REFERENCES github_connections(id) ON DELETE CASCADE,
    repo_id INTEGER NOT NULL,
    owner VARCHAR(255) NOT NULL,
    repo_name VARCHAR(255) NOT NULL,
    full_name VARCHAR(500) NOT NULL,
    html_url VARCHAR(500),
    default_branch VARCHAR(100) DEFAULT 'main',
    require_approval BOOLEAN DEFAULT FALSE,
    auto_approve_patterns JSONB DEFAULT '[]',
    repo_metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_github_repositories_connection ON github_repositories(connection_id);
CREATE INDEX IF NOT EXISTS idx_github_repositories_repo_id ON github_repositories(repo_id);
CREATE INDEX IF NOT EXISTS idx_github_repositories_full_name ON github_repositories(full_name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_github_repositories_unique ON github_repositories(connection_id, repo_id);

-- GitHub Actions workflow runs
CREATE TABLE IF NOT EXISTS github_workflow_runs (
    id SERIAL PRIMARY KEY,
    repository_id INTEGER NOT NULL REFERENCES github_repositories(id) ON DELETE CASCADE,
    run_id INTEGER NOT NULL,
    run_number INTEGER,
    workflow_name VARCHAR(255) NOT NULL,
    workflow_id INTEGER,
    status VARCHAR(50) NOT NULL,
    conclusion VARCHAR(50),
    head_branch VARCHAR(255) NOT NULL,
    head_sha VARCHAR(64) NOT NULL,
    event VARCHAR(50),
    html_url VARCHAR(500),
    created_by VARCHAR(255),
    
    -- Approval gate fields
    approval_required BOOLEAN DEFAULT FALSE,
    approval_status VARCHAR(50) DEFAULT 'pending',
    approved_by VARCHAR(255),
    approved_at TIMESTAMP,
    approval_comment TEXT,
    
    -- Timing
    created_at_github TIMESTAMP,
    updated_at_github TIMESTAMP,
    run_started_at TIMESTAMP,
    run_completed_at TIMESTAMP,
    
    -- Metadata
    run_metadata JSONB DEFAULT '{}',
    
    -- Timestamps
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_github_workflow_runs_repository ON github_workflow_runs(repository_id);
CREATE INDEX IF NOT EXISTS idx_github_workflow_runs_run_id ON github_workflow_runs(run_id);
CREATE INDEX IF NOT EXISTS idx_github_workflow_runs_status ON github_workflow_runs(status);
CREATE INDEX IF NOT EXISTS idx_github_workflow_runs_branch ON github_workflow_runs(head_branch);
CREATE INDEX IF NOT EXISTS idx_github_workflow_runs_sha ON github_workflow_runs(head_sha);
CREATE INDEX IF NOT EXISTS idx_github_workflow_runs_approval_status ON github_workflow_runs(approval_status);
CREATE INDEX IF NOT EXISTS idx_github_workflow_runs_created_at ON github_workflow_runs(created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_github_workflow_runs_unique ON github_workflow_runs(repository_id, run_id);

-- GitHub Actions jobs
CREATE TABLE IF NOT EXISTS github_workflow_jobs (
    id SERIAL PRIMARY KEY,
    workflow_run_id INTEGER NOT NULL REFERENCES github_workflow_runs(id) ON DELETE CASCADE,
    job_id INTEGER NOT NULL,
    job_name VARCHAR(255) NOT NULL,
    status VARCHAR(50) NOT NULL,
    conclusion VARCHAR(50),
    html_url VARCHAR(500),
    
    -- Timing
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    
    -- Metadata
    job_metadata JSONB DEFAULT '{}',
    steps JSONB DEFAULT '[]',
    
    -- Timestamps
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_github_workflow_jobs_run ON github_workflow_jobs(workflow_run_id);
CREATE INDEX IF NOT EXISTS idx_github_workflow_jobs_job_id ON github_workflow_jobs(job_id);
CREATE INDEX IF NOT EXISTS idx_github_workflow_jobs_status ON github_workflow_jobs(status);
CREATE INDEX IF NOT EXISTS idx_github_workflow_jobs_name ON github_workflow_jobs(job_name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_github_workflow_jobs_unique ON github_workflow_jobs(workflow_run_id, job_id);

-- Comments
COMMENT ON TABLE github_connections IS 'GitHub/GitHub Enterprise connections with API credentials';
COMMENT ON TABLE github_repositories IS 'GitHub repositories being monitored for workflow runs';
COMMENT ON TABLE github_workflow_runs IS 'GitHub Actions workflow runs with approval gates';
COMMENT ON TABLE github_workflow_jobs IS 'Individual jobs within GitHub Actions workflow runs';

COMMENT ON COLUMN github_workflow_runs.approval_required IS 'Whether this workflow run requires Diffplane approval';
COMMENT ON COLUMN github_workflow_runs.approval_status IS 'Approval status: pending, approved, rejected, not_required';
COMMENT ON COLUMN github_repositories.auto_approve_patterns IS 'Branch patterns that auto-approve (e.g., ["main", "develop", "release/*"])';
