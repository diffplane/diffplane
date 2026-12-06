"""check runs: what an Ansible --check --diff run says a deployment would change

check_runs: one check run of a change against an environment (its console log,
or the json callback's output, sent from CI or the UI).
check_results: one row per host, task and loop item, with the diff.

Revision ID: 0002_check_runs
Revises: 0001_facts_store
Create Date: 2026-10-23 09:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0002_check_runs'
down_revision = '0001_facts_store'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('check_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('change_id', sa.String(), nullable=False),
    sa.Column('environment', sa.String(), nullable=False),
    sa.Column('source', sa.String(), nullable=False),
    sa.Column('source_ref', sa.String(), nullable=True),
    sa.Column('commit_sha', sa.String(), nullable=True),
    sa.Column('playbook', sa.String(), nullable=True),
    sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('recorded_by', sa.String(), nullable=True),
    sa.Column('recorded_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_check_runs_change_id'), 'check_runs', ['change_id'], unique=False)
    op.create_index(op.f('ix_check_runs_environment'), 'check_runs', ['environment'], unique=False)
    op.create_index(op.f('ix_check_runs_recorded_at'), 'check_runs', ['recorded_at'], unique=False)
    op.create_table('check_results',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('check_run_id', sa.Integer(), nullable=False),
    sa.Column('host', sa.String(), nullable=False),
    sa.Column('task', sa.String(), nullable=False),
    sa.Column('role', sa.String(), nullable=True),
    sa.Column('module', sa.String(), nullable=True),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('target', sa.String(), nullable=True),
    sa.Column('diff', sa.Text(), nullable=True),
    sa.Column('plus', sa.Integer(), nullable=False),
    sa.Column('minus', sa.Integer(), nullable=False),
    sa.Column('message', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['check_run_id'], ['check_runs.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_check_results_check_run_id'), 'check_results', ['check_run_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_check_results_check_run_id'), table_name='check_results')
    op.drop_table('check_results')
    op.drop_index(op.f('ix_check_runs_recorded_at'), table_name='check_runs')
    op.drop_index(op.f('ix_check_runs_environment'), table_name='check_runs')
    op.drop_index(op.f('ix_check_runs_change_id'), table_name='check_runs')
    op.drop_table('check_runs')
