"""when a change was opened, for ordering the Changes list

changes.opened_at: for a release Change, when its earliest open merge request was
opened (else the earliest MR merged into the branch). The list shows unapproved
changes first, newest-opened first. Release Changes are backfilled from
gitlab_merge_requests (NULL when the branch has no MRs); other changes from created_at.

Revision ID: 0010_change_opened_at
Revises: 0009_deploy_permissions
Create Date: 2026-10-19 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0010_change_opened_at'
down_revision = '0009_deploy_permissions'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('changes', sa.Column('opened_at', sa.DateTime(), nullable=True))
    op.create_index(op.f('ix_changes_opened_at'), 'changes', ['opened_at'], unique=False)
    op.execute("""
        UPDATE changes SET opened_at = created_at
        WHERE COALESCE(CASE WHEN payload LIKE '{%' THEN payload::json ->> 'source' END, '')
              <> 'gitlab-release-sync'
    """)
    # Release Changes (payload source gitlab-release-sync): earliest open MR into or
    # out of the branch, else the earliest merged into it. The next sync keeps it current.
    op.execute("""
        UPDATE changes c SET opened_at = COALESCE(
            (SELECT min(mr.created_at_gitlab)
               FROM gitlab_merge_requests mr JOIN gitlab_projects p ON p.id = mr.project_id
              WHERE p.project_id = (c.payload::json ->> 'project_id')::int
                AND mr.state = 'opened'
                AND c.payload::json ->> 'branch' IN (mr.source_branch, mr.target_branch)),
            (SELECT min(mr.created_at_gitlab)
               FROM gitlab_merge_requests mr JOIN gitlab_projects p ON p.id = mr.project_id
              WHERE p.project_id = (c.payload::json ->> 'project_id')::int
                AND mr.state = 'merged'
                AND mr.target_branch = c.payload::json ->> 'branch'))
        WHERE c.payload LIKE '{%' AND c.payload::json ->> 'source' = 'gitlab-release-sync'
    """)


def downgrade() -> None:
    op.drop_index(op.f('ix_changes_opened_at'), table_name='changes')
    op.drop_column('changes', 'opened_at')
