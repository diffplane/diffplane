CREATE TABLE IF NOT EXISTS changes (
  id TEXT PRIMARY KEY,
  repository TEXT NOT NULL,
  environment TEXT NOT NULL,
  status TEXT NOT NULL,
  risk_score INTEGER NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_changes_created_at ON changes (created_at DESC);
