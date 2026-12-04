"""who may deploy each repository

deploy_permissions holds, per repository and environment ("*" = default), the
minimum role and optionally the specific users allowed to deploy and roll back.
Without rows, editors and admins may deploy, as before.

Revision ID: 0009_deploy_permissions
Revises: 0008_vcs_identities
Create Date: 2026-10-16 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0009_deploy_permissions'
down_revision = '0008_vcs_identities'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('deploy_permissions',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('repository', sa.String(), nullable=False),
    sa.Column('environment', sa.String(), nullable=False),
    sa.Column('min_role', sa.String(), nullable=False),
    sa.Column('users', sa.Text(), nullable=False),
    sa.Column('updated_by', sa.String(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('repository', 'environment', name='uq_deploy_permissions_repo_env')
    )
    op.create_index(op.f('ix_deploy_permissions_repository'), 'deploy_permissions', ['repository'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_deploy_permissions_repository'), table_name='deploy_permissions')
    op.drop_table('deploy_permissions')
