"""custom compliance templates and per-repository default

compliance_templates: release notes formats added by admins, next to the built-in
ones in templates/compliance. repository_release_templates: the format a
repository's release notes are generated in by default.

Revision ID: 0015_compliance_templates
Revises: 0014_security_keys_release_notes
Create Date: 2026-10-23 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0015_compliance_templates'
down_revision = '0014_security_keys_release_notes'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('compliance_templates',
    sa.Column('key', sa.String(), nullable=False),
    sa.Column('title', sa.String(), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('created_by', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('updated_by', sa.String(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('repository_release_templates',
    sa.Column('repository', sa.String(), nullable=False),
    sa.Column('template', sa.String(), nullable=False),
    sa.Column('updated_by', sa.String(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('repository')
    )


def downgrade() -> None:
    op.drop_table('repository_release_templates')
    op.drop_table('compliance_templates')
