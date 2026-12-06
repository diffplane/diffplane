"""per-repository deploy settings; deployments record their executor

deploy_configs holds, per repository and environment ("*" = default), the executor
(ansible, terraform, argocd) and its settings. A deployment records which executor
ran it and a snapshot of the resolved settings and source. Existing deployments are
the manual Ansible flow, hence the server default.

Revision ID: 0007_deploy_configs
Revises: 0006_decision_commit
Create Date: 2026-10-16 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0007_deploy_configs'
down_revision = '0006_decision_commit'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('deploy_configs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('repository', sa.String(), nullable=False),
    sa.Column('environment', sa.String(), nullable=False),
    sa.Column('executor', sa.String(), nullable=False),
    sa.Column('settings', sa.Text(), nullable=False),
    sa.Column('updated_by', sa.String(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('repository', 'environment', name='uq_deploy_configs_repo_env')
    )
    op.create_index(op.f('ix_deploy_configs_repository'), 'deploy_configs', ['repository'], unique=False)
    op.add_column('deployments', sa.Column('executor', sa.String(), server_default='ansible', nullable=False))
    op.add_column('deployments', sa.Column('executor_config', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('deployments', 'executor_config')
    op.drop_column('deployments', 'executor')
    op.drop_index(op.f('ix_deploy_configs_repository'), table_name='deploy_configs')
    op.drop_table('deploy_configs')
