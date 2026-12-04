"""security finding mitigations and security approvers

security_mitigations: false positives, compensating controls and accepted risks
for a finding (by fingerprint) in one repository, proposed by an editor and
decided by a security approver. security_approvers: who may decide them.

Revision ID: 0016_security_mitigations
Revises: 0015_compliance_templates
Create Date: 2026-10-23 16:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0016_security_mitigations'
down_revision = '0015_compliance_templates'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('security_mitigations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('gitlab_project_id', sa.BigInteger(), nullable=False),
    sa.Column('fingerprint', sa.String(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('reason', sa.Text(), nullable=False),
    sa.Column('tool', sa.String(), nullable=True),
    sa.Column('title', sa.String(), nullable=True),
    sa.Column('severity', sa.String(), nullable=True),
    sa.Column('category', sa.String(), nullable=True),
    sa.Column('cves', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('package', sa.String(), nullable=True),
    sa.Column('location', sa.String(), nullable=True),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('expires_at', sa.DateTime(), nullable=True),
    sa.Column('proposed_by', sa.String(), nullable=False),
    sa.Column('proposed_at', sa.DateTime(), nullable=False),
    sa.Column('change_id', sa.String(), nullable=True),
    sa.Column('decided_by', sa.String(), nullable=True),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.Column('decision_comment', sa.Text(), nullable=True),
    sa.Column('revoked_by', sa.String(), nullable=True),
    sa.Column('revoked_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_security_mitigations_gitlab_project_id'), 'security_mitigations', ['gitlab_project_id'], unique=False)
    op.create_index(op.f('ix_security_mitigations_fingerprint'), 'security_mitigations', ['fingerprint'], unique=False)
    op.create_index('uq_security_mitigations_open', 'security_mitigations', ['gitlab_project_id', 'fingerprint'],
                    unique=True, postgresql_where=sa.text("status IN ('proposed', 'approved')"))
    op.create_table('security_approvers',
    sa.Column('username', sa.String(), nullable=False),
    sa.Column('added_by', sa.String(), nullable=False),
    sa.Column('added_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('username')
    )


def downgrade() -> None:
    op.drop_table('security_approvers')
    op.drop_index('uq_security_mitigations_open', table_name='security_mitigations')
    op.drop_index(op.f('ix_security_mitigations_fingerprint'), table_name='security_mitigations')
    op.drop_index(op.f('ix_security_mitigations_gitlab_project_id'), table_name='security_mitigations')
    op.drop_table('security_mitigations')
