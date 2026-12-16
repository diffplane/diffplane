"""Transactions pinned to the state a plan was made from

A transaction opened with base_serial serves that version to Terraform, so a saved
plan stays applicable while others change other resources of the same state.

Revision ID: 0002_tfstate_pinned
Revises: 0001_tfstate_store
"""
from alembic import op
import sqlalchemy as sa

revision = '0002_tfstate_pinned'
down_revision = '0001_tfstate_store'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('tf_transactions', sa.Column('pinned', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('tf_transactions', 'pinned')
