"""security mitigations record the worst view of their finding

A mitigation is decided on what the approver is shown. It used to copy the title and
severity of whichever finding happened to be proposed from -- possibly a report an
editor uploaded claiming LOW for a CVE others report as critical and exploited. A
mitigation now stores the highest severity, the KEV and public-exploit flags and the
sources seen for its fingerprint, and stops covering the finding if it is later seen
as worse (plugins/security_scan/mitigations.py).

Existing mitigations get false flags; ones on findings now known to be exploited
therefore need re-approval, which is intended.

Revision ID: 0019_mitigation_worst_view
Revises: 0018_append_only
Create Date: 2026-12-07 13:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0019_mitigation_worst_view'
down_revision = '0018_append_only'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("security_mitigations", sa.Column("known_exploited", sa.Boolean(), nullable=False,
                                                    server_default=sa.false()))
    op.add_column("security_mitigations", sa.Column("public_exploit", sa.Boolean(), nullable=False,
                                                    server_default=sa.false()))
    op.add_column("security_mitigations", sa.Column("sources", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("security_mitigations", "sources")
    op.drop_column("security_mitigations", "public_exploit")
    op.drop_column("security_mitigations", "known_exploited")
