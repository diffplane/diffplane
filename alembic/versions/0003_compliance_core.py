"""compliance moves into core

The attestation_ledged_soc2 plugin's tables become core tables: soc2_* is renamed to
compliance_*, controls record which framework registered them, and evidence records
who submitted and who reviewed it.

Renaming keeps the attestation chain intact. The chain hash and the Ed25519 signature
cover column values, not the table name, so every existing attestation still verifies.

Revision ID: 0003_compliance
Revises: 0002_queue
Create Date: 2026-10-03 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0003_compliance'
down_revision = '0002_queue'
branch_labels = None
depends_on = None

TABLES = {
    'soc2_controls': ('compliance_controls', ['control_code', 'id', 'status']),
    'soc2_evidence': ('compliance_evidence', ['control_code', 'id', 'status']),
    'soc2_attestations': ('compliance_attestations', ['control_code', 'id']),
}


def _rename(old_table, new_table, columns):
    op.rename_table(old_table, new_table)
    # Postgres keeps the id sequence's old name across a table rename. It still works
    # (the default refers to it by OID), but rename it so the schema reads consistently.
    op.execute(f'ALTER SEQUENCE {old_table}_id_seq RENAME TO {new_table}_id_seq')
    op.execute(f'ALTER TABLE {new_table} RENAME CONSTRAINT {old_table}_pkey TO {new_table}_pkey')
    if 'attestations' in new_table:
        op.execute(f'ALTER TABLE {new_table} RENAME CONSTRAINT {old_table}_attestation_hash_key '
                   f'TO {new_table}_attestation_hash_key')
    for column in columns:
        op.execute(f'ALTER INDEX ix_{old_table}_{column} RENAME TO ix_{new_table}_{column}')


def upgrade() -> None:
    for old, (new, columns) in TABLES.items():
        _rename(old, new, columns)

    # Existing controls were all seeded or created through the SOC2 plugin.
    op.add_column('compliance_controls', sa.Column('framework', sa.String(), server_default='custom', nullable=False))
    op.execute("UPDATE compliance_controls SET framework = 'SOC2'")
    op.create_index(op.f('ix_compliance_controls_framework'), 'compliance_controls', ['framework'], unique=False)

    op.add_column('compliance_evidence', sa.Column('submitted_by', sa.String(), nullable=True))
    op.add_column('compliance_evidence', sa.Column('reviewed_by', sa.String(), nullable=True))
    op.add_column('compliance_evidence', sa.Column('reviewed_at', sa.DateTime(), nullable=True))
    op.add_column('compliance_evidence', sa.Column('review_comment', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('compliance_evidence', 'review_comment')
    op.drop_column('compliance_evidence', 'reviewed_at')
    op.drop_column('compliance_evidence', 'reviewed_by')
    op.drop_column('compliance_evidence', 'submitted_by')
    op.drop_index(op.f('ix_compliance_controls_framework'), table_name='compliance_controls')
    op.drop_column('compliance_controls', 'framework')

    for old, (new, columns) in TABLES.items():
        _rename(new, old, columns)
