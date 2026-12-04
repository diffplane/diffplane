"""approvals and deployments record the commit they are for

A change that tracks a branch (release Changes from the GitLab sync) is approved
commit by commit: each decision records the commit it was made on, only decisions on
the current commit count, and a deployment records the approved commit so a queued
one is refused once the branch has moved. Existing rows have no commit, which is how
changes without a branch continue to behave.

Revision ID: 0006_decision_commit
Revises: 0005_gitlab_mrs
Create Date: 2026-10-16 09:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0006_decision_commit'
down_revision = '0005_gitlab_mrs'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('change_approvals', sa.Column('commit_sha', sa.String(), nullable=True))
    op.add_column('deployments', sa.Column('commit_sha', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('deployments', 'commit_sha')
    op.drop_column('change_approvals', 'commit_sha')
