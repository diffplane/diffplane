"""cost rules per workspace, changed four-eyes (plugins/c3x/rules.py)

cost_policy_proposals: values proposed for the cost rule of one OpenTofu workspace
(tfstate), or the global rule (workspace NULL). cost_policy_decisions: an admin other
than the proposer approves or rejects, signed over the proposal's values. Both are
append-only. cost_estimates.workspace records where an estimated plan ran, which
picks the rule.

Revision ID: 0024_cost_policies
Revises: 0023_cost_estimates
Create Date: 2026-12-16 14:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = '0024_cost_policies'
down_revision = '0023_cost_estimates'
branch_labels = None
depends_on = None

APPEND_ONLY = ("cost_policy_proposals", "cost_policy_decisions")


def upgrade() -> None:
    op.add_column("cost_estimates", sa.Column("workspace", sa.String(), nullable=True))
    op.create_table(
        "cost_policy_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace", sa.String(), nullable=True),
        sa.Column("extra_approver_threshold", sa.Numeric(14, 2), nullable=False),
        sa.Column("far_multiplier", sa.Numeric(6, 2), nullable=False),
        sa.Column("unavailable_requires_approver", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("proposed_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_cost_policy_proposals_workspace", "cost_policy_proposals", ["workspace"])
    op.create_table(
        "cost_policy_decisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proposal_id", sa.Integer(), sa.ForeignKey("cost_policy_proposals.id"), nullable=False, unique=True),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.String(), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=True),
        sa.CheckConstraint("decision IN ('approved', 'rejected')", name="ck_cost_policy_decision"),
    )
    # Append-only, like the other governance records (function from 0018).
    for table in APPEND_ONLY:
        op.execute(f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION diffplane_append_only()
        """)
        op.execute(f"""
            CREATE TRIGGER {table}_no_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION diffplane_append_only()
        """)


def downgrade() -> None:
    for table in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.drop_table("cost_policy_decisions")
    op.drop_index("ix_cost_policy_proposals_workspace", table_name="cost_policy_proposals")
    op.drop_table("cost_policy_proposals")
    op.drop_column("cost_estimates", "workspace")
