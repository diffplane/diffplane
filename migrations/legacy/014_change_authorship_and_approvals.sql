-- Change authorship and recorded approvals.
--
-- Enables the four-eyes control that the SOX policy examples describe but which the
-- application could not enforce: approving a change flipped its status on a single
-- call from a single editor, no per-approver detail was kept, and there was no author
-- to compare an approver against.
--
-- Two guarantees are placed in the database rather than only in application code:
--
--   * UNIQUE (change_id, approver) -- one person cannot supply two of the approvals
--     required by a policy, even through concurrent requests.
--   * A CHECK on decision, so only 'approved' and 'rejected' can be stored.

ALTER TABLE changes ADD COLUMN IF NOT EXISTS author VARCHAR(255);

-- Author is nullable: changes created before this migration have no recorded author,
-- and self-approval cannot be judged for them. The application treats an unknown
-- author as "cannot verify" rather than "verified".
CREATE INDEX IF NOT EXISTS idx_changes_author ON changes(author);

CREATE TABLE IF NOT EXISTS change_approvals (
    id             SERIAL PRIMARY KEY,
    change_id      VARCHAR(255) NOT NULL,
    approver       VARCHAR(255) NOT NULL,
    approver_role  VARCHAR(50),
    decision       VARCHAR(20)  NOT NULL,
    comment        TEXT,
    created_at     TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_change_approvals_decision CHECK (decision IN ('approved', 'rejected'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_change_approvals_change_approver
    ON change_approvals(change_id, approver);
CREATE INDEX IF NOT EXISTS idx_change_approvals_change ON change_approvals(change_id);
CREATE INDEX IF NOT EXISTS idx_change_approvals_created ON change_approvals(created_at DESC);

COMMENT ON TABLE change_approvals IS 'Individual approve/reject decisions; four-eyes is counted from distinct approvers here';
COMMENT ON COLUMN changes.author IS 'Who authored the change; an author may not approve their own change';
