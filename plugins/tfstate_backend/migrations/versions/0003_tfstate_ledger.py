"""The state ledger: chained, signed versions; signed transactions, tokens and
workspace settings; append-only history; the production lock

As Diffplane's own governance records (alembic 0018, 0020): the records that say
what the state is and who may change it are signed with the governance key, state
versions are hash-chained per workspace, and the tables holding history may only be
added to. A trigger refuses UPDATE, DELETE and TRUNCATE on them. The trigger and the
tables belong to the migration role; the application connects as another role
(migrate.py grants it SELECT and INSERT only on these), which cannot disable them.

Revision ID: 0003_tfstate_ledger
Revises: 0002_tfstate_pinned
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0003_tfstate_ledger'
down_revision = '0002_tfstate_pinned'
branch_labels = None
depends_on = None

APPEND_ONLY = (
    "tf_state_versions",
    "tf_resource_changes",
    "tf_workspace_settings",
    "tf_token_revocations",
    "tf_installation_environments",
)

J = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')
BigID = sa.BigInteger().with_variant(sa.Integer(), 'sqlite')


def upgrade():
    op.add_column('tf_state_versions', sa.Column('prev_hash', sa.String(64), nullable=True))
    op.add_column('tf_state_versions', sa.Column('record_hash', sa.String(64), nullable=True))
    op.add_column('tf_state_versions', sa.Column('signature', sa.Text(), nullable=True))
    op.add_column('tf_transactions', sa.Column('signature', sa.Text(), nullable=True))
    op.add_column('tf_transactions', sa.Column('opened_version_id', sa.BigInteger(), nullable=True))
    op.execute("UPDATE tf_transactions SET opened_version_id = base_version_id")
    op.add_column('tf_tokens', sa.Column('signature', sa.Text(), nullable=True))

    op.create_table(
        'tf_workspace_settings',
        sa.Column('id', BigID, primary_key=True, autoincrement=True),
        sa.Column('workspace', sa.String(128), nullable=False),
        sa.Column('environment', sa.String(), nullable=True),
        sa.Column('require_transaction', sa.Boolean(), nullable=False),
        sa.Column('protected', J, nullable=False),
        sa.Column('frozen', sa.Boolean(), nullable=False),
        sa.Column('deleted', sa.Boolean(), nullable=False),
        sa.Column('changed_by', sa.String(), nullable=True),
        sa.Column('changed_at', sa.DateTime(), nullable=False),
        sa.Column('signature', sa.Text(), nullable=True),
    )
    op.create_index('ix_tf_workspace_settings_workspace', 'tf_workspace_settings', ['workspace'])
    op.create_table(
        'tf_token_revocations',
        sa.Column('token_id', sa.String(32), primary_key=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=False),
        sa.Column('revoked_by', sa.String(), nullable=True),
    )
    op.create_table(
        'tf_installation_environments',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('environment', sa.String(20), nullable=False),
        sa.Column('recorded_at', sa.DateTime(), nullable=False),
        sa.Column('hostname', sa.String(255), nullable=True),
    )
    # Tokens revoked before this revision keep being refused.
    op.execute("INSERT INTO tf_token_revocations (token_id, revoked_at, revoked_by) "
               "SELECT id, revoked_at, 'migration' FROM tf_tokens WHERE revoked_at IS NOT NULL")

    if op.get_bind().dialect.name != 'postgresql':
        return
    op.execute("""
        CREATE FUNCTION tfstate_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '% on % is not permitted: Terraform state history is append-only',
                TG_OP, TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
        END;
        $$ LANGUAGE plpgsql
    """)
    for table in APPEND_ONLY:
        op.execute(f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION tfstate_append_only()
        """)
        op.execute(f"""
            CREATE TRIGGER {table}_no_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION tfstate_append_only()
        """)


def downgrade():
    if op.get_bind().dialect.name == 'postgresql':
        for table in APPEND_ONLY:
            op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
            op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute("DROP FUNCTION IF EXISTS tfstate_append_only()")
    op.drop_table('tf_installation_environments')
    op.drop_table('tf_token_revocations')
    op.drop_index('ix_tf_workspace_settings_workspace', table_name='tf_workspace_settings')
    op.drop_table('tf_workspace_settings')
    op.drop_column('tf_tokens', 'signature')
    op.drop_column('tf_transactions', 'opened_version_id')
    op.drop_column('tf_transactions', 'signature')
    op.drop_column('tf_state_versions', 'signature')
    op.drop_column('tf_state_versions', 'record_hash')
    op.drop_column('tf_state_versions', 'prev_hash')
