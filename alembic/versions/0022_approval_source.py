"""change_approvals.source: where a decision was made

Approvals given on a GitLab merge request count too (plugins.gitlab_cicd.mr_approvals):
the release sync records them as decisions of the matching Diffplane user, signed by
Diffplane. `source` names where the decision was made ("gitlab:<project>!<iid>"), and
the signature covers it, so an approval cannot be passed off as made somewhere else.
Empty for decisions made in Diffplane, whose signed record is unchanged.

Revision ID: 0022_approval_source
Revises: 0021_one_active_deployment
Create Date: 2026-12-11 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = '0022_approval_source'
down_revision = '0021_one_active_deployment'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("change_approvals", sa.Column("source", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("change_approvals", "source")
