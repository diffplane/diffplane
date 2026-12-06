"""gitlab merge requests tracked by the release sync; 64-bit pipeline and job IDs

Merge requests into or out of release branches, kept by the GitLab plugin's release
sync so the tracking page can show them alongside their pipelines.

GitLab.com pipeline and job IDs passed 2^31 in 2025, so storing any current
pipeline failed with "integer out of range". Both columns become BIGINT.

Revision ID: 0005_gitlab_mrs
Revises: 0004_author
Create Date: 2026-10-16 08:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0005_gitlab_mrs'
down_revision = '0004_author'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column('gitlab_pipelines', 'pipeline_id', type_=sa.BigInteger(), existing_type=sa.Integer(), existing_nullable=False)
    op.alter_column('gitlab_jobs', 'job_id', type_=sa.BigInteger(), existing_type=sa.Integer(), existing_nullable=False)
    op.create_table('gitlab_merge_requests',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=False),
    sa.Column('mr_iid', sa.Integer(), nullable=False),
    sa.Column('title', sa.String(), nullable=False),
    sa.Column('state', sa.String(), nullable=False),
    sa.Column('source_branch', sa.String(), nullable=False),
    sa.Column('target_branch', sa.String(), nullable=False),
    sa.Column('author', sa.String(), nullable=True),
    sa.Column('web_url', sa.String(), nullable=True),
    sa.Column('sha', sa.String(), nullable=True),
    sa.Column('draft', sa.Boolean(), nullable=True),
    sa.Column('created_at_gitlab', sa.DateTime(), nullable=True),
    sa.Column('updated_at_gitlab', sa.DateTime(), nullable=True),
    sa.Column('merged_at', sa.DateTime(), nullable=True),
    sa.Column('mr_metadata', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['project_id'], ['gitlab_projects.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('project_id', 'mr_iid', name='uq_gitlab_mr_project_iid')
    )
    op.create_index(op.f('ix_gitlab_merge_requests_id'), 'gitlab_merge_requests', ['id'], unique=False)
    op.create_index(op.f('ix_gitlab_merge_requests_project_id'), 'gitlab_merge_requests', ['project_id'], unique=False)
    op.create_index(op.f('ix_gitlab_merge_requests_state'), 'gitlab_merge_requests', ['state'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_gitlab_merge_requests_state'), table_name='gitlab_merge_requests')
    op.drop_index(op.f('ix_gitlab_merge_requests_project_id'), table_name='gitlab_merge_requests')
    op.drop_index(op.f('ix_gitlab_merge_requests_id'), table_name='gitlab_merge_requests')
    op.drop_table('gitlab_merge_requests')
    op.alter_column('gitlab_jobs', 'job_id', type_=sa.Integer(), existing_type=sa.BigInteger(), existing_nullable=False)
    op.alter_column('gitlab_pipelines', 'pipeline_id', type_=sa.Integer(), existing_type=sa.BigInteger(), existing_nullable=False)
