-- Migration 012: Add dependencies column to terraform_state_resources table
-- Allows storing a JSON array of dependent resource addresses for visual graph rendering.

ALTER TABLE terraform_state_resources ADD COLUMN IF NOT EXISTS dependencies TEXT;
