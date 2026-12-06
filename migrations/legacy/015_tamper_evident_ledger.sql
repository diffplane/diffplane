-- Tamper-evident audit log and signed attestation ledger.
--
-- Both tables previously claimed integrity properties they did not have: the audit
-- log was described as "immutable" while being an ordinary table, and attestation
-- "signatures" were unkeyed SHA-256 digests over caller-supplied input, reproducible
-- by anyone who could call the API.
--
-- Each record now stores the hash of its predecessor, so altering or removing one
-- invalidates every record after it. Attestations additionally carry an Ed25519
-- signature and the public key needed to check it, so an auditor can verify a
-- sign-off without trusting the system that produced it.
--
-- Existing rows keep NULL hashes. They pre-date the chain and cannot be
-- retrospectively bound to it; verification reports where the chain begins rather
-- than pretending they are covered.

ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS prev_hash   VARCHAR(64);
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS record_hash VARCHAR(64);

CREATE INDEX IF NOT EXISTS idx_audit_log_record_hash ON audit_log(record_hash);

ALTER TABLE soc2_attestations ADD COLUMN IF NOT EXISTS prev_hash   VARCHAR(64);
ALTER TABLE soc2_attestations ADD COLUMN IF NOT EXISTS record_hash VARCHAR(64);
ALTER TABLE soc2_attestations ADD COLUMN IF NOT EXISTS signature   TEXT;
ALTER TABLE soc2_attestations ADD COLUMN IF NOT EXISTS public_key  TEXT;

CREATE INDEX IF NOT EXISTS idx_soc2_attestations_record_hash ON soc2_attestations(record_hash);

COMMENT ON COLUMN audit_log.prev_hash IS 'record_hash of the preceding audit record; NULL for rows predating the chain';
COMMENT ON COLUMN audit_log.record_hash IS 'Keyed HMAC over this record and prev_hash; recomputing it requires LEDGER_HMAC_KEY';
COMMENT ON COLUMN soc2_attestations.signature IS 'Ed25519 signature over the attestation payload';
COMMENT ON COLUMN soc2_attestations.public_key IS 'Public half of the signing key, so the signature can be checked independently';
