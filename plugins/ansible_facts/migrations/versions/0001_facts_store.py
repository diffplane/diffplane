"""facts store: runs, snapshots, values and the views over them

fact_runs: deployments whose facts were captured (copied from Diffplane).
fact_snapshots: one host's complete facts, before or after one deployment.
fact_values: every leaf of a snapshot, one row per fact path.

The facts_* views answer what a deployment changed (facts_changes,
facts_change_summary) and where a value lives across hosts (facts_hierarchy). The
plugin's API reads them; they are also the supported way to query the store with SQL.

Revision ID: 0001_facts_store
Revises:
Create Date: 2026-10-22 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0001_facts_store'
down_revision = None
branch_labels = None
depends_on = None


def fact(path: str) -> str:
    """The top-level fact a path belongs to; command output by command."""
    return (f"substring({path} from CASE WHEN {path} LIKE 'commands.%' "
            f"THEN '^commands\\.[^.\\[]+' ELSE '^[^.\\[]+' END) AS fact")


VIEWS = [
    # Every value, with the snapshot and run it belongs to.
    ("facts_values", f"""
        SELECT s.deployment_id, r.change_id, s.environment, r.commit_sha, s.phase, s.host, s.groups,
               s.captured_at, v.path, {fact('v.path')}, v.value, v.volatile
        FROM fact_snapshots s
        JOIN fact_runs r USING (deployment_id)
        JOIN fact_values v ON v.snapshot_id = s.id
    """),
    # Hosts with facts from both passes of a deployment: the ones a diff means anything for.
    ("facts_host_pairs", """
        SELECT a.deployment_id, r.change_id, a.environment, r.commit_sha, a.host, a.groups,
               b.id AS before_id, a.id AS after_id, a.captured_at
        FROM fact_snapshots a
        JOIN fact_runs r USING (deployment_id)
        JOIN fact_snapshots b
          ON b.deployment_id = a.deployment_id AND b.host = a.host AND b.phase = 'before' AND b.status = 'ok'
        WHERE a.phase = 'after' AND a.status = 'ok'
    """),
    # What each deployment changed on each host.
    ("facts_changes", f"""
        SELECT p.deployment_id, p.change_id, p.environment, p.commit_sha, p.host, p.groups, p.captured_at,
               d.path, {fact('d.path')}, d.before_value, d.after_value,
               CASE WHEN d.before_value IS NULL THEN 'added'
                    WHEN d.after_value IS NULL THEN 'removed'
                    ELSE 'changed' END AS change,
               d.volatile
        FROM facts_host_pairs p
        JOIN LATERAL (
            SELECT COALESCE(a.path, b.path) AS path, b.value AS before_value, a.value AS after_value,
                   COALESCE(a.volatile, b.volatile) AS volatile
            FROM (SELECT path, value, volatile FROM fact_values WHERE snapshot_id = p.before_id) b
            FULL JOIN (SELECT path, value, volatile FROM fact_values WHERE snapshot_id = p.after_id) a
              ON a.path = b.path
            WHERE a.value IS DISTINCT FROM b.value
        ) d ON true
    """),
    # The same change on several hosts, once. scope 'environment': every host the
    # deployment captured changed the same way.
    ("facts_change_summary", """
        SELECT c.deployment_id, c.change_id, c.environment, c.path, c.fact, c.change,
               c.before_value, c.after_value, c.volatile,
               count(*) AS host_count, string_agg(c.host, ', ' ORDER BY c.host) AS hosts,
               CASE WHEN count(*) = n.hosts THEN 'environment' ELSE 'hosts' END AS scope
        FROM facts_changes c
        JOIN (SELECT deployment_id, count(*) AS hosts FROM facts_host_pairs GROUP BY deployment_id) n
          USING (deployment_id)
        GROUP BY c.deployment_id, c.change_id, c.environment, c.path, c.fact, c.change,
                 c.before_value, c.after_value, c.volatile, n.hosts
    """),
    # One row per run.
    ("facts_runs", """
        SELECT r.*,
               count(*) FILTER (WHERE s.phase = 'before' AND s.status = 'ok') AS hosts_before,
               count(*) FILTER (WHERE s.phase = 'after' AND s.status = 'ok') AS hosts_after,
               count(*) FILTER (WHERE s.status <> 'ok') AS unreachable,
               (SELECT count(*) FROM facts_changes fc
                 WHERE fc.deployment_id = r.deployment_id AND NOT fc.volatile) AS changed_facts,
               (SELECT count(DISTINCT fc.host) FROM facts_changes fc
                 WHERE fc.deployment_id = r.deployment_id AND NOT fc.volatile) AS changed_hosts
        FROM fact_runs r
        LEFT JOIN fact_snapshots s USING (deployment_id)
        GROUP BY r.deployment_id
    """),
    # Each host's facts as last captured -- before or after, by whichever deployment.
    ("facts_latest", f"""
        SELECT l.environment, l.host, l.groups, l.deployment_id, l.phase, l.captured_at, l.id AS snapshot_id,
               v.path, {fact('v.path')}, v.value, v.volatile
        FROM (SELECT DISTINCT ON (environment, host) *
              FROM fact_snapshots
              WHERE status = 'ok'
              ORDER BY environment, host, captured_at DESC, id DESC) l
        JOIN fact_values v ON v.snapshot_id = l.id
    """),
    # Hiera's hierarchy read backwards: for each value, the least specific level at
    # which all hosts agree on it.
    #   common       every host, in every environment
    #   environment  every host in the environment
    #   group        every host of an Ansible group in the environment (2+ hosts)
    #   host         the host alone
    # Volatile facts are left out: they would never be anything but host level.
    ("facts_hierarchy", """
        WITH v AS (
            SELECT environment, host, groups, path, value FROM facts_latest WHERE NOT volatile
        ),
        all_hosts AS (SELECT count(DISTINCT (environment, host)) AS n FROM v),
        env_hosts AS (SELECT environment, count(DISTINCT host) AS n FROM v GROUP BY environment),
        group_hosts AS (
            SELECT environment, g.grp, count(DISTINCT host) AS n
            FROM (SELECT DISTINCT environment, host, groups FROM v) h,
                 jsonb_array_elements_text(h.groups) AS g(grp)
            WHERE g.grp NOT IN ('all', 'ungrouped')
            GROUP BY environment, g.grp
        ),
        common AS (
            SELECT path, min(value) AS value, count(*) AS hosts FROM v
            GROUP BY path
            HAVING count(DISTINCT value) = 1 AND count(*) = (SELECT n FROM all_hosts)
        ),
        env AS (
            SELECT v.environment, v.path, min(v.value) AS value, count(*) AS hosts
            FROM v JOIN env_hosts e USING (environment)
            WHERE v.path NOT IN (SELECT path FROM common)
            GROUP BY v.environment, v.path, e.n
            HAVING count(DISTINCT v.value) = 1 AND count(*) = e.n
        ),
        grp AS (
            SELECT v.environment, g.grp, v.path, min(v.value) AS value, count(*) AS hosts
            FROM v CROSS JOIN LATERAL jsonb_array_elements_text(v.groups) AS g(grp)
            JOIN group_hosts gh ON gh.environment = v.environment AND gh.grp = g.grp
            WHERE gh.n >= 2
              AND v.path NOT IN (SELECT path FROM common)
              AND NOT EXISTS (SELECT 1 FROM env WHERE env.environment = v.environment AND env.path = v.path)
            GROUP BY v.environment, g.grp, v.path, gh.n
            HAVING count(DISTINCT v.value) = 1 AND count(*) = gh.n
        )
        SELECT 'common' AS level, 1 AS level_rank, NULL::text AS environment, '*' AS scope,
               path, value, hosts FROM common
        UNION ALL
        SELECT 'environment', 2, environment, environment, path, value, hosts FROM env
        UNION ALL
        SELECT 'group', 3, environment, grp, path, value, hosts FROM grp
        UNION ALL
        SELECT 'host', 4, v.environment, v.host, v.path, v.value, 1
        FROM v
        WHERE v.path NOT IN (SELECT path FROM common)
          AND NOT EXISTS (SELECT 1 FROM env WHERE env.environment = v.environment AND env.path = v.path)
          AND NOT EXISTS (SELECT 1 FROM grp WHERE grp.environment = v.environment AND grp.path = v.path
                                              AND v.groups ? grp.grp)
    """),
]


def upgrade() -> None:
    op.create_table('fact_runs',
    sa.Column('deployment_id', sa.String(), nullable=False),
    sa.Column('change_id', sa.String(), nullable=False),
    sa.Column('repository', sa.String(), nullable=True),
    sa.Column('environment', sa.String(), nullable=False),
    sa.Column('commit_sha', sa.String(), nullable=True),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('status', sa.String(), nullable=True),
    sa.Column('triggered_by', sa.String(), nullable=True),
    sa.Column('triggered_at', sa.DateTime(), nullable=True),
    sa.Column('completed_at', sa.DateTime(), nullable=True),
    sa.Column('plan', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('recorded_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('deployment_id')
    )
    op.create_index(op.f('ix_fact_runs_change_id'), 'fact_runs', ['change_id'], unique=False)
    op.create_index(op.f('ix_fact_runs_environment'), 'fact_runs', ['environment'], unique=False)
    op.create_table('fact_snapshots',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('deployment_id', sa.String(), nullable=False),
    sa.Column('environment', sa.String(), nullable=False),
    sa.Column('phase', sa.String(), nullable=False),
    sa.Column('host', sa.String(), nullable=False),
    sa.Column('groups', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('facts', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('fact_count', sa.Integer(), nullable=False),
    sa.Column('captured_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['deployment_id'], ['fact_runs.deployment_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('deployment_id', 'phase', 'host', name='uq_fact_snapshots_dep_phase_host')
    )
    op.create_index(op.f('ix_fact_snapshots_captured_at'), 'fact_snapshots', ['captured_at'], unique=False)
    op.create_index(op.f('ix_fact_snapshots_deployment_id'), 'fact_snapshots', ['deployment_id'], unique=False)
    op.create_index(op.f('ix_fact_snapshots_environment'), 'fact_snapshots', ['environment'], unique=False)
    op.create_index(op.f('ix_fact_snapshots_host'), 'fact_snapshots', ['host'], unique=False)
    op.create_table('fact_values',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('snapshot_id', sa.Integer(), nullable=False),
    sa.Column('path', sa.String(), nullable=False),
    sa.Column('value', sa.Text(), nullable=False),
    sa.Column('volatile', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['snapshot_id'], ['fact_snapshots.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('snapshot_id', 'path', name='uq_fact_values_snapshot_path')
    )
    for name, sql in VIEWS:
        op.execute(f"CREATE VIEW {name} AS {sql}")


def downgrade() -> None:
    for name, _ in reversed(VIEWS):
        op.execute(f"DROP VIEW IF EXISTS {name}")
    op.drop_table('fact_values')
    op.drop_index(op.f('ix_fact_snapshots_host'), table_name='fact_snapshots')
    op.drop_index(op.f('ix_fact_snapshots_environment'), table_name='fact_snapshots')
    op.drop_index(op.f('ix_fact_snapshots_deployment_id'), table_name='fact_snapshots')
    op.drop_index(op.f('ix_fact_snapshots_captured_at'), table_name='fact_snapshots')
    op.drop_table('fact_snapshots')
    op.drop_index(op.f('ix_fact_runs_environment'), table_name='fact_runs')
    op.drop_index(op.f('ix_fact_runs_change_id'), table_name='fact_runs')
    op.drop_table('fact_runs')
