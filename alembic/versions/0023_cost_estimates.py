"""cost_estimates: the monthly cost of a change (plugins/c3x)

One row per estimate attempt: the figures policies decide on (planned, current and
difference per month, currency), the tool and its version (c3x), and its JSON with
its SHA-256 as evidence. Failed attempts keep the reason, so "cost unavailable" is
always explained. An estimate is bound to the change's subject and commit when it was
made; one for an earlier subject is not used.

Revision ID: 0023_cost_estimates
Revises: 0022_approval_source
Create Date: 2026-12-16 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0023_cost_estimates'
down_revision = '0022_approval_source'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cost_estimates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("change_id", sa.String(), nullable=False),
        sa.Column("subject_hash", sa.String(), nullable=True),
        sa.Column("commit_sha", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("config_source", sa.String(), nullable=True),
        sa.Column("tool", sa.String(), nullable=False, server_default="c3x"),
        sa.Column("tool_version", sa.String(), nullable=True),
        sa.Column("currency", sa.String(), nullable=True),
        sa.Column("total_monthly_cost", sa.Numeric(14, 2), nullable=True),
        sa.Column("past_total_monthly_cost", sa.Numeric(14, 2), nullable=True),
        sa.Column("diff_monthly_cost", sa.Numeric(14, 2), nullable=True),
        sa.Column("caveat_count", sa.Integer(), nullable=True),
        sa.Column("compared_to_change_id", sa.String(), nullable=True),
        sa.Column("diff_vs_previous_monthly_cost", sa.Numeric(14, 2), nullable=True),
        sa.Column("summary", postgresql.JSONB(), nullable=True),
        sa.Column("raw", postgresql.JSONB(), nullable=True),
        sa.Column("raw_sha256", sa.String(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_cost_estimates_change_id", "cost_estimates", ["change_id"])
    op.create_index("ix_cost_estimates_change_created", "cost_estimates", ["change_id", "created_at"])
    # Evidence: append-only like the other governance records (function from 0018;
    # migrate.py grants the application role SELECT and INSERT only).
    op.execute("""
        CREATE TRIGGER cost_estimates_append_only
        BEFORE UPDATE OR DELETE ON cost_estimates
        FOR EACH ROW EXECUTE FUNCTION diffplane_append_only()
    """)
    op.execute("""
        CREATE TRIGGER cost_estimates_no_truncate
        BEFORE TRUNCATE ON cost_estimates
        FOR EACH STATEMENT EXECUTE FUNCTION diffplane_append_only()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS cost_estimates_no_truncate ON cost_estimates")
    op.execute("DROP TRIGGER IF EXISTS cost_estimates_append_only ON cost_estimates")
    op.drop_index("ix_cost_estimates_change_created", table_name="cost_estimates")
    op.drop_index("ix_cost_estimates_change_id", table_name="cost_estimates")
    op.drop_table("cost_estimates")
