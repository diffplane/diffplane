"""tfdriftcheck plugin: drift targets and drift checks

Revision ID: 0025_drift_checks
Revises: 0024_cost_policies

drift_targets: the OpenTofu workspaces to check (found from the last successful
apply, or added by an admin). drift_checks: one row per check, append-only.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0025_drift_checks'
down_revision = '0024_cost_policies'
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "drift_targets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("key", sa.String, nullable=False, unique=True),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("repository", sa.String, nullable=False),
        sa.Column("environment", sa.String, nullable=False),
        sa.Column("datacenter", sa.String, nullable=True),
        sa.Column("workspace", sa.String, nullable=True),
        sa.Column("working_dir", sa.String, nullable=False, server_default="."),
        sa.Column("executor_id", sa.String, nullable=True),
        sa.Column("variables", JSON, nullable=True),
        sa.Column("source", JSON, nullable=True),
        sa.Column("commit_sha", sa.String, nullable=True),
        sa.Column("deployment_id", sa.String, nullable=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("inventory", JSON, nullable=True),
        sa.Column("ignore", JSON, nullable=True),
        sa.Column("created_by", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_by", sa.String, nullable=True),
        sa.Column("updated_at", sa.DateTime, nullable=True),
        sa.CheckConstraint("kind IN ('deployment', 'manual')", name="ck_drift_targets_kind"),
    )
    op.create_index("ix_drift_targets_repository", "drift_targets", ["repository"])
    op.create_table(
        "drift_checks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("target_id", sa.Integer, nullable=False),
        sa.Column("target_key", sa.String, nullable=False),
        sa.Column("repository", sa.String, nullable=False),
        sa.Column("environment", sa.String, nullable=False),
        sa.Column("workspace", sa.String, nullable=True),
        sa.Column("executor_id", sa.String, nullable=True),
        sa.Column("commit_sha", sa.String, nullable=True),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("exit_code", sa.Integer, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("drifted_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("unmanaged_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("findings", JSON, nullable=True),
        sa.Column("unmanaged", JSON, nullable=True),
        sa.Column("managed", JSON, nullable=True),
        sa.Column("inventory_kinds", JSON, nullable=True),
        sa.Column("inventory_error", sa.Text, nullable=True),
        sa.Column("fingerprint", sa.String, nullable=True),
        sa.Column("change_id", sa.String, nullable=True),
        sa.Column("log", sa.Text, nullable=True),
        sa.Column("triggered_by", sa.String, nullable=False),
        sa.Column("started_at", sa.DateTime, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.CheckConstraint("status IN ('in_sync', 'drift', 'error')", name="ck_drift_checks_status"),
    )
    op.create_index("ix_drift_checks_target_id", "drift_checks", ["target_id"])
    op.create_index("ix_drift_checks_change_id", "drift_checks", ["change_id"])
    op.create_index("ix_drift_checks_target_created", "drift_checks", ["target_id", "created_at"])
    # Evidence: append-only like the other governance records (function from 0018;
    # migrate.py grants the application role SELECT and INSERT only).
    op.execute("""
        CREATE TRIGGER drift_checks_append_only
        BEFORE UPDATE OR DELETE ON drift_checks
        FOR EACH ROW EXECUTE FUNCTION diffplane_append_only()
    """)
    op.execute("""
        CREATE TRIGGER drift_checks_no_truncate
        BEFORE TRUNCATE ON drift_checks
        FOR EACH STATEMENT EXECUTE FUNCTION diffplane_append_only()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS drift_checks_no_truncate ON drift_checks")
    op.execute("DROP TRIGGER IF EXISTS drift_checks_append_only ON drift_checks")
    op.drop_index("ix_drift_checks_target_created", table_name="drift_checks")
    op.drop_index("ix_drift_checks_change_id", table_name="drift_checks")
    op.drop_index("ix_drift_checks_target_id", table_name="drift_checks")
    op.drop_table("drift_checks")
    op.drop_index("ix_drift_targets_repository", table_name="drift_targets")
    op.drop_table("drift_targets")
