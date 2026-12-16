"""Terraform state store: workspaces, versions, instances, changes, transactions, locks, tokens

The tfstate_* views are the supported way to query the store with SQL (they leave
out the attributes, which may hold secrets):

    tfstate_resources        the live managed and data instances of every workspace
    tfstate_changes          every change to every instance, with who, when, which
                             transaction and change
    tfstate_activity         open transactions and the locks they hold

Revision ID: 0001_tfstate_store
Revises:
Create Date: 2026-12-16 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0001_tfstate_store'
down_revision = None
branch_labels = None
depends_on = None

J = postgresql.JSONB(astext_type=sa.Text())

VIEWS = [
    ("tfstate_resources", """
        SELECT r.workspace, w.environment, r.address, r.resource_address, r.module, r.mode, r.type, r.name,
               r.provider, r.index_key, r.status, r.deposed, r.dependencies, r.version_id,
               v.serial AS changed_in_serial, v.created_by AS changed_by, r.updated_at AS changed_at
        FROM tf_resource_instances r
        JOIN tf_workspaces w ON w.name = r.workspace AND w.deleted_at IS NULL
        JOIN tf_state_versions v ON v.id = r.version_id
    """),
    ("tfstate_changes", """
        SELECT c.workspace, c.address, c.mode, c.action, v.serial, v.source, c.tx_id, v.change_id,
               v.created_by, v.created_at, c.version_id
        FROM tf_resource_changes c
        JOIN tf_state_versions v ON v.id = c.version_id
    """),
    ("tfstate_activity", """
        SELECT t.workspace, t.id AS tx_id, t.status, t.scope, t.change_id, t.approved, t.created_by,
               t.created_at, t.expires_at, l.id AS lock_id, l.info->>'Operation' AS operation,
               l.info->>'Who' AS who, l.created_at AS locked_at
        FROM tf_transactions t
        LEFT JOIN tf_locks l ON l.tx_id = t.id
        WHERE t.status = 'open'
    """),
]


def upgrade() -> None:
    op.create_table(
        'tf_workspaces',
        sa.Column('name', sa.String(128), primary_key=True),
        sa.Column('lineage', sa.String(64), nullable=True),
        sa.Column('serial', sa.BigInteger(), nullable=False),
        sa.Column('current_version_id', sa.BigInteger(), nullable=True),
        sa.Column('environment', sa.String(), nullable=True),
        sa.Column('require_transaction', sa.Boolean(), nullable=False),
        sa.Column('protected', J, nullable=False),
        sa.Column('frozen', sa.Boolean(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('created_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
    )
    op.create_table(
        'tf_state_versions',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('workspace', sa.String(128), sa.ForeignKey('tf_workspaces.name', ondelete='CASCADE'), nullable=False),
        sa.Column('serial', sa.BigInteger(), nullable=False),
        sa.Column('lineage', sa.String(64), nullable=False),
        sa.Column('terraform_version', sa.String(32), nullable=True),
        sa.Column('state', J, nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('source', sa.String(16), nullable=False),
        sa.Column('parent_version_id', sa.BigInteger(), nullable=True),
        sa.Column('tx_id', sa.String(36), nullable=True),
        sa.Column('change_id', sa.String(), nullable=True),
        sa.Column('client_serial', sa.BigInteger(), nullable=True),
        sa.Column('summary', J, nullable=False),
        sa.Column('created_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.UniqueConstraint('workspace', 'serial', name='uq_tf_state_versions_ws_serial'),
    )
    op.create_index('ix_tf_state_versions_ws_id', 'tf_state_versions', ['workspace', 'id'])
    op.create_index('ix_tf_state_versions_tx_id', 'tf_state_versions', ['tx_id'])
    op.create_index('ix_tf_state_versions_change_id', 'tf_state_versions', ['change_id'])
    op.create_index('ix_tf_state_versions_created_at', 'tf_state_versions', ['created_at'])

    op.create_table(
        'tf_resource_instances',
        sa.Column('workspace', sa.String(128), sa.ForeignKey('tf_workspaces.name', ondelete='CASCADE'), primary_key=True),
        sa.Column('address', sa.String(1024), primary_key=True),
        sa.Column('resource_address', sa.String(1024), nullable=False),
        sa.Column('module', sa.String(1024), nullable=True),
        sa.Column('mode', sa.String(16), nullable=False),
        sa.Column('type', sa.String(255), nullable=False),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('provider', sa.String(512), nullable=True),
        sa.Column('index_key', J, nullable=True),
        sa.Column('deposed', sa.String(32), nullable=True),
        sa.Column('status', sa.String(32), nullable=True),
        sa.Column('schema_version', sa.Integer(), nullable=True),
        sa.Column('attributes', J, nullable=True),
        sa.Column('sensitive_attributes', J, nullable=False),
        sa.Column('dependencies', J, nullable=False),
        sa.Column('create_before_destroy', sa.Boolean(), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('version_id', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_tf_resource_instances_type', 'tf_resource_instances', ['type'])

    op.create_table(
        'tf_resource_changes',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('version_id', sa.BigInteger(), sa.ForeignKey('tf_state_versions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('workspace', sa.String(128), nullable=False),
        sa.Column('address', sa.String(1024), nullable=False),
        sa.Column('mode', sa.String(16), nullable=False),
        sa.Column('action', sa.String(8), nullable=False),
        sa.Column('tx_id', sa.String(36), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_tf_resource_changes_version_id', 'tf_resource_changes', ['version_id'])
    op.create_index('ix_tf_resource_changes_ws_addr', 'tf_resource_changes', ['workspace', 'address'])

    op.create_table(
        'tf_transactions',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('workspace', sa.String(128), sa.ForeignKey('tf_workspaces.name', ondelete='CASCADE'), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('scope', J, nullable=False),
        sa.Column('base_version_id', sa.BigInteger(), nullable=True),
        sa.Column('last_client_serial', sa.BigInteger(), nullable=True),
        sa.Column('change_id', sa.String(), nullable=True),
        sa.Column('environment', sa.String(), nullable=True),
        sa.Column('approved', sa.Boolean(), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('plan_summary', J, nullable=True),
        sa.Column('dependents', J, nullable=False),
        sa.Column('last_refusal', J, nullable=True),
        sa.Column('created_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('closed_at', sa.DateTime(), nullable=True),
        sa.Column('closed_by', sa.String(), nullable=True),
    )
    op.create_index('ix_tf_transactions_workspace', 'tf_transactions', ['workspace'])
    op.create_index('ix_tf_transactions_status', 'tf_transactions', ['status'])
    op.create_index('ix_tf_transactions_change_id', 'tf_transactions', ['change_id'])

    op.create_table(
        'tf_locks',
        sa.Column('id', sa.String(64), primary_key=True),
        sa.Column('workspace', sa.String(128), sa.ForeignKey('tf_workspaces.name', ondelete='CASCADE'), nullable=False),
        sa.Column('tx_id', sa.String(36), sa.ForeignKey('tf_transactions.id', ondelete='CASCADE'), nullable=True),
        sa.Column('info', J, nullable=False),
        sa.Column('holder', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_tf_locks_workspace', 'tf_locks', ['workspace'])

    op.create_table(
        'tf_tokens',
        sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('secret_sha256', sa.String(64), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('workspaces', J, nullable=False),
        sa.Column('permission', sa.String(8), nullable=False),
        sa.Column('tx_id', sa.String(36), sa.ForeignKey('tf_transactions.id', ondelete='CASCADE'), nullable=True),
        sa.Column('created_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.Column('last_used_at', sa.DateTime(), nullable=True),
    )

    for name, sql in VIEWS:
        op.execute(f"CREATE VIEW {name} AS {sql}")


def downgrade() -> None:
    for name, _ in reversed(VIEWS):
        op.execute(f"DROP VIEW IF EXISTS {name}")
    for table in ('tf_tokens', 'tf_locks', 'tf_transactions', 'tf_resource_changes', 'tf_resource_instances',
                  'tf_state_versions', 'tf_workspaces'):
        op.drop_table(table)
