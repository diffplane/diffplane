"""environment names are case-insensitive in deploy settings and permissions

Deploy targets are lowercase ("staging", "production"); settings saved for "STAGING" were
never found for them. Names are now stored lowercase. A row is left as it is when
its lowercase name already exists for the repository.

Revision ID: 0012_environment_case
Revises: 0011_approval_targets
Create Date: 2026-10-19 18:00:00.000000
"""
from alembic import op


revision = '0012_environment_case'
down_revision = '0011_approval_targets'
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ('deploy_configs', 'deploy_permissions'):
        op.execute(f"""
            UPDATE {table} t SET environment = lower(t.environment)
            WHERE t.environment <> lower(t.environment)
              AND NOT EXISTS (SELECT 1 FROM {table} o
                              WHERE o.repository = t.repository AND o.environment = lower(t.environment))
        """)


def downgrade() -> None:
    pass  # the original capitalisation is not kept
