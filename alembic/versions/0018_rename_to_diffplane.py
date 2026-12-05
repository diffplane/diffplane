"""Rename the product to Diffplane: vcs_identities.veridiff_username

The product was called VeriDiff. The one database name that carried it is the
column linking a VCS account to a local user, and its index. Both are renamed in
place, so existing links are kept.

Revision ID: 0018_rename_to_diffplane
Revises: 0017_security_finding_cwes
Create Date: 2026-12-05 09:00:00.000000
"""
from alembic import op


revision = '0018_rename_to_diffplane'
down_revision = '0017_security_finding_cwes'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column('vcs_identities', 'veridiff_username', new_column_name='diffplane_username')
    op.execute('ALTER INDEX ix_vcs_identities_veridiff_username RENAME TO ix_vcs_identities_diffplane_username')


def downgrade() -> None:
    op.execute('ALTER INDEX ix_vcs_identities_diffplane_username RENAME TO ix_vcs_identities_veridiff_username')
    op.alter_column('vcs_identities', 'diffplane_username', new_column_name='veridiff_username')
