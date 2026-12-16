"""decisions per deploy target

change_approvals.environment: the target a decision is for. Release Changes of a
repository with release targets (e.g. STAGING and PRODUCTION) are approved for each target
separately, so one person holds one decision per change and target. Existing
decisions are for their change's environment.

Revision ID: 0011_approval_targets
Revises: 0010_change_opened_at
Create Date: 2026-10-19 16:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0011_approval_targets'
down_revision = '0010_change_opened_at'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('change_approvals', sa.Column('environment', sa.String(), nullable=True))
    op.execute("""
        UPDATE change_approvals a SET environment = c.environment
        FROM changes c WHERE c.id = a.change_id
    """)
    # Decisions on changes that no longer exist keep a placeholder rather than block the migration.
    op.execute("UPDATE change_approvals SET environment = 'unknown' WHERE environment IS NULL")
    op.alter_column('change_approvals', 'environment', nullable=False)
    op.drop_constraint('uq_change_approvals_change_approver', 'change_approvals', type_='unique')
    op.create_unique_constraint('uq_change_approvals_change_approver_env', 'change_approvals',
                                ['change_id', 'approver', 'environment'])


def downgrade() -> None:
    # Keeps one decision per person: the latest, as before this revision.
    op.execute("""
        DELETE FROM change_approvals a USING change_approvals b
        WHERE a.change_id = b.change_id AND a.approver = b.approver
          AND (a.created_at, a.id) < (b.created_at, b.id)
    """)
    op.drop_constraint('uq_change_approvals_change_approver_env', 'change_approvals', type_='unique')
    op.create_unique_constraint('uq_change_approvals_change_approver', 'change_approvals',
                                ['change_id', 'approver'])
    op.drop_column('change_approvals', 'environment')
