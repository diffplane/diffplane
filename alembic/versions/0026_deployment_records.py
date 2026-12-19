"""deployment_records: one signed, chained ledger record per finished deployment

Revision ID: 0026_deployment_records
Revises: 0025_drift_checks

Each finished deployment gets one record (services.deployment_records): who
approved which commit, what ran where, its result and what it changed. Records are
chained (HMAC, LEDGER_HMAC_KEY) and signed with the governance key. The table is
append-only like the other governance records (migration 0018; migrate.py grants
the application role SELECT and INSERT only).
"""

from alembic import op
import sqlalchemy as sa

revision = '0026_deployment_records'
down_revision = '0025_drift_checks'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "deployment_records",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("deployment_id", sa.String, nullable=False, unique=True),
        sa.Column("change_id", sa.String, nullable=False),
        sa.Column("environment", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("completed_at", sa.DateTime, nullable=True),
        sa.Column("sealed_at", sa.DateTime, nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("prev_hash", sa.String(64), nullable=True),
        sa.Column("record_hash", sa.String(64), nullable=False),
        sa.Column("signature", sa.Text, nullable=True),
    )
    op.create_index("ix_deployment_records_change_id", "deployment_records", ["change_id"])
    op.create_index("ix_deployment_records_completed_at", "deployment_records", ["completed_at"])
    op.create_index("ix_deployment_records_sealed_at", "deployment_records", ["sealed_at"])
    op.execute("""
        CREATE TRIGGER deployment_records_append_only
        BEFORE UPDATE OR DELETE ON deployment_records
        FOR EACH ROW EXECUTE FUNCTION diffplane_append_only()
    """)
    op.execute("""
        CREATE TRIGGER deployment_records_no_truncate
        BEFORE TRUNCATE ON deployment_records
        FOR EACH STATEMENT EXECUTE FUNCTION diffplane_append_only()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS deployment_records_no_truncate ON deployment_records")
    op.execute("DROP TRIGGER IF EXISTS deployment_records_append_only ON deployment_records")
    op.drop_index("ix_deployment_records_sealed_at", table_name="deployment_records")
    op.drop_index("ix_deployment_records_completed_at", table_name="deployment_records")
    op.drop_index("ix_deployment_records_change_id", table_name="deployment_records")
    op.drop_table("deployment_records")
