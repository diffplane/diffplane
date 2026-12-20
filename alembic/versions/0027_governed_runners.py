"""governed runners (plugins/governed_runner)

runner_proposals: one version of a runner's definition (where it runs, the image
pinned to a digest, plain environment variables; never secrets). runner_decisions:
an admin other than the proposer approves or rejects, signed over the definition.
Both append-only. runner_launches: each start of a runner for one deployment, the
job token as a hash only, and how it ended.

Revision ID: 0027_governed_runners
Revises: 0026_deployment_records
Create Date: 2026-12-19 18:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = '0027_governed_runners'
down_revision = '0026_deployment_records'
branch_labels = None
depends_on = None

APPEND_ONLY = ("runner_proposals", "runner_decisions")


def upgrade() -> None:
    op.create_table(
        "runner_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("definition", sa.Text(), nullable=False),
        sa.Column("retire", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("proposed_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('ecs', 'eks', 'receptor')", name="ck_runner_kind"),
    )
    op.create_index("ix_runner_proposals_runner_id", "runner_proposals", ["runner_id"])
    op.create_table(
        "runner_decisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proposal_id", sa.Integer(), sa.ForeignKey("runner_proposals.id"), nullable=False, unique=True),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.String(), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=True),
        sa.CheckConstraint("decision IN ('approved', 'rejected')", name="ck_runner_decision"),
    )
    op.create_table(
        "runner_launches",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("deployment_id", sa.String(), nullable=False),
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("proposal_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("token_sha256", sa.String(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("job", sa.Text(), nullable=True),
        sa.Column("job_secrets", sa.Text(), nullable=True),
        sa.Column("source_sha256", sa.String(), nullable=True),
        sa.Column("aws_session", sa.Text(), nullable=True),
        sa.Column("external_id", sa.String(), nullable=True),
        sa.Column("task_definition_arn", sa.String(), nullable=True),
        sa.Column("image", sa.String(), nullable=True),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("reported_exit_code", sa.Integer(), nullable=True),
        sa.Column("stop_reason", sa.Text(), nullable=True),
        sa.Column("log", sa.Text(), nullable=True),
        sa.Column("events", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_runner_launches_deployment_id", "runner_launches", ["deployment_id"])
    op.create_index("ix_runner_launches_runner_id", "runner_launches", ["runner_id"])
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
    op.drop_index("ix_runner_launches_runner_id", table_name="runner_launches")
    op.drop_index("ix_runner_launches_deployment_id", table_name="runner_launches")
    op.drop_table("runner_launches")
    op.drop_table("runner_decisions")
    op.drop_index("ix_runner_proposals_runner_id", table_name="runner_proposals")
    op.drop_table("runner_proposals")
