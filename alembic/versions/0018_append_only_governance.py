"""append-only governance records, signed approvals and deployment orders

The records that say who decided what -- the audit log and its checkpoints,
approval decisions, attestations, signed release notes -- may only ever be added to.
A trigger refuses UPDATE, DELETE and TRUNCATE on them. The trigger and the tables
are owned by the migration role; the application connects as a separate role
(migrate.py grants it what it needs) that cannot drop or disable them. A database
superuser still can, which is why the records are also signed (core.signer) and the
audit chain is checkpointed outside the database (services.audit_integrity).

Approvals become append-only: the UNIQUE (change_id, approver, environment)
constraint is replaced, because a revised decision is a new row. Each decision gets
the hash of what was reviewed (subject_hash) and a signature; each deployment gets
a signed order.

Revision ID: 0018_append_only
Revises: 0017_security_finding_cwes
Create Date: 2026-12-07 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0018_append_only'
down_revision = '0017_security_finding_cwes'
branch_labels = None
depends_on = None

APPEND_ONLY = (
    "audit_log",
    "audit_checkpoints",
    "change_approvals",
    "compliance_attestations",
    "release_notes_documents",
    "release_notes_signatures",
)


def upgrade() -> None:
    op.create_table(
        "audit_checkpoints",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("head_id", sa.Integer(), nullable=False),
        sa.Column("head_hash", sa.String(64), nullable=False),
        sa.Column("chained_count", sa.Integer(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=True),
    )

    op.drop_constraint("uq_change_approvals_change_approver_env", "change_approvals", type_="unique")
    op.add_column("change_approvals", sa.Column("subject_hash", sa.String(64), nullable=True))
    op.add_column("change_approvals", sa.Column("signature", sa.Text(), nullable=True))
    op.create_index("ix_change_approvals_change_approver_env", "change_approvals",
                    ["change_id", "approver", "environment"])

    op.add_column("deployments", sa.Column("subject_hash", sa.String(64), nullable=True))
    op.add_column("deployments", sa.Column("order_signature", sa.Text(), nullable=True))

    op.execute("""
        CREATE FUNCTION diffplane_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '% on % is not permitted: governance records are append-only',
                TG_OP, TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
        END;
        $$ LANGUAGE plpgsql
    """)
    for table in APPEND_ONLY:
        op.execute(f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION diffplane_append_only()
        """)
        op.execute(f"""
            CREATE TRIGGER {table}_no_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION diffplane_append_only()
        """)


def downgrade() -> None:
    for table in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
    op.execute("DROP FUNCTION IF EXISTS diffplane_append_only()")
    op.drop_column("deployments", "order_signature")
    op.drop_column("deployments", "subject_hash")
    op.drop_index("ix_change_approvals_change_approver_env", table_name="change_approvals")
    op.drop_column("change_approvals", "signature")
    op.drop_column("change_approvals", "subject_hash")
    # Restoring the unique constraint fails if anyone revised a decision since.
    op.create_unique_constraint("uq_change_approvals_change_approver_env", "change_approvals",
                                ["change_id", "approver", "environment"])
    op.drop_table("audit_checkpoints")
