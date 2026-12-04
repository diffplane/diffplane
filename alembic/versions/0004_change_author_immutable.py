"""change author is fixed once recorded

The author of a change is whoever submitted it. Reassigning it would let someone make
another person the author and then approve their own change, so the database refuses
any UPDATE that alters a recorded author. The application refuses too (an ORM event on
Change.author); this trigger also covers writes that bypass the application.

A NULL author (rows predating migration 014) may still be filled in once.

Revision ID: 0004_author
Revises: 0003_compliance
Create Date: 2026-10-03 14:45:00.000000
"""
from alembic import op


revision = '0004_author'
down_revision = '0003_compliance'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION changes_author_immutable() RETURNS trigger AS $$
        BEGIN
            IF OLD.author IS NOT NULL AND NEW.author IS DISTINCT FROM OLD.author THEN
                RAISE EXCEPTION 'author of change % is % and cannot be changed', OLD.id, OLD.author
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER changes_author_immutable
        BEFORE UPDATE OF author ON changes
        FOR EACH ROW EXECUTE FUNCTION changes_author_immutable()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS changes_author_immutable ON changes")
    op.execute("DROP FUNCTION IF EXISTS changes_author_immutable()")
