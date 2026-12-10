"""one active deployment per change, environment and datacenter; deployment origin

GitLab CI asks Diffplane to deploy (api.ci_deploy), and CI retries jobs. Two requests
for the same change and place must never both run. The API checks first; this
partial unique index makes the database the arbiter when two requests race past
that check.

An installation that already holds two active deployments of the same change to the
same place (possible before this check existed) is migrated without the index: the
API check still applies, and the warning prints the statement to create the index
once those deployments have finished.

Revision ID: 0021_one_active_deployment
Revises: 0020_installation_env
Create Date: 2026-12-10 12:00:00.000000
"""
import logging

from alembic import op
import sqlalchemy as sa

revision = '0021_one_active_deployment'
down_revision = '0020_installation_env'
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

INDEX = "uq_deployments_one_active"
CREATE_INDEX = f"""CREATE UNIQUE INDEX {INDEX} ON deployments (change_id, environment, COALESCE(datacenter, ''))
    WHERE status IN ('pending', 'running')"""


def upgrade() -> None:
    op.add_column("deployments", sa.Column("origin", sa.Text(), nullable=True))
    bind = op.get_bind()
    duplicates = bind.execute(sa.text("""
        SELECT change_id, environment, COALESCE(datacenter, '') AS dc, count(*)
        FROM deployments WHERE status IN ('pending', 'running')
        GROUP BY 1, 2, 3 HAVING count(*) > 1
    """)).fetchall()
    if duplicates:
        logger.warning("Not creating %s: %d change/environment/datacenter combinations have several "
                       "active deployments (%s). Once they have finished, run as the schema owner: %s",
                       INDEX, len(duplicates), ", ".join(f"{d[0]}@{d[1]}/{d[2] or '-'}" for d in duplicates[:5]),
                       " ".join(CREATE_INDEX.split()))
        return
    op.execute(CREATE_INDEX)


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
    op.drop_column("deployments", "origin")
