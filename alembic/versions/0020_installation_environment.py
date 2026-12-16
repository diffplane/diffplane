"""Installation environment history (core.environment)

Every environment the database has been started in, append-only. Once it has run as
production, the application refuses to start against it with development features
(DIFFPLANE_ENV other than PRODUCTION).

Revision ID: 0020_installation_env
Revises: 0019_mitigation_worst_view
"""
from alembic import op
import sqlalchemy as sa

revision = '0020_installation_env'
down_revision = '0019_mitigation_worst_view'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "installation_environments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("environment", sa.String(20), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.Column("hostname", sa.String(255), nullable=True),
    )
    # The append-only function comes from 0018.
    op.execute("""
        CREATE TRIGGER installation_environments_append_only
        BEFORE UPDATE OR DELETE ON installation_environments
        FOR EACH ROW EXECUTE FUNCTION diffplane_append_only()
    """)
    op.execute("""
        CREATE TRIGGER installation_environments_no_truncate
        BEFORE TRUNCATE ON installation_environments
        FOR EACH STATEMENT EXECUTE FUNCTION diffplane_append_only()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS installation_environments_no_truncate ON installation_environments")
    op.execute("DROP TRIGGER IF EXISTS installation_environments_append_only ON installation_environments")
    op.drop_table("installation_environments")
