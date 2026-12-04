"""VCS accounts linked to Diffplane users

Release Changes list the GitLab authors of the MRs merged into them, and none of
those people may approve. A GitLab username matches the Diffplane user of the same
name unless vcs_identities maps it to someone else.

Revision ID: 0008_vcs_identities
Revises: 0007_deploy_configs
Create Date: 2026-10-16 11:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0008_vcs_identities'
down_revision = '0007_deploy_configs'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('vcs_identities',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('platform', sa.String(), nullable=False),
    sa.Column('external_username', sa.String(), nullable=False),
    sa.Column('diffplane_username', sa.String(), nullable=False),
    sa.Column('created_by', sa.String(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('platform', 'external_username', name='uq_vcs_identities_platform_user')
    )
    op.create_index(op.f('ix_vcs_identities_diffplane_username'), 'vcs_identities', ['diffplane_username'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_vcs_identities_diffplane_username'), table_name='vcs_identities')
    op.drop_table('vcs_identities')
