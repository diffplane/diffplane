"""CWE ids on security findings

security_findings.cwes: the weaknesses (CWE-<n>) a tool names for a finding, so
findings of different scanners can be grouped. Null for findings stored before.

Revision ID: 0017_security_finding_cwes
Revises: 0016_security_mitigations
Create Date: 2026-10-23 18:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0017_security_finding_cwes'
down_revision = '0016_security_mitigations'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('security_findings', sa.Column('cwes', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('security_findings', 'cwes')
