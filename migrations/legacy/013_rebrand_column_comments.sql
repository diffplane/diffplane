-- Rebrand column comments from the former product name to Diffplane.
--
-- Migrations 007 and 008 were edited in place as part of the rename. Their
-- schema DDL is unchanged, but COMMENT ON is an executable statement, not an
-- SQL comment -- so a database that already ran those files still carries the
-- old wording. Re-baselining the checksums alone would leave the files and the
-- database disagreeing.
--
-- This migration re-issues the affected comments so both converge:
--   * a fresh install runs 007/008 with the new text, then this is a no-op
--   * an existing install re-baselines 007/008, then this corrects the text
--
-- COMMENT ON is idempotent; it overwrites whatever is there.

COMMENT ON COLUMN gitlab_pipelines.approval_required IS 'Whether this pipeline requires Diffplane approval';
COMMENT ON COLUMN github_workflow_runs.approval_required IS 'Whether this workflow run requires Diffplane approval';
