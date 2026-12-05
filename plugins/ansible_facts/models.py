"""Tables of the facts store (plugins/ansible_facts/db.py; migrations in
plugins/ansible_facts/migrations).

Each host's complete facts are kept as captured (fact_snapshots.facts), and every
leaf again as a row (fact_values), which is what the diff and hierarchy views
compare. The views are in the migration.
"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB

from .db import FactsBase


class FactRun(FactsBase):
    """One deployment whose facts were captured, as Diffplane knew it then."""
    __tablename__ = "fact_runs"

    deployment_id = Column(String, primary_key=True)
    change_id = Column(String, nullable=False, index=True)
    repository = Column(String, nullable=True)
    environment = Column(String, nullable=False, index=True)
    commit_sha = Column(String, nullable=True)
    kind = Column(String, nullable=False, default="deploy")     # deploy | rollback
    status = Column(String, nullable=True)                      # the deployment's outcome
    triggered_by = Column(String, nullable=True)
    triggered_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    # What was gathered and why, worked out from the repository's code (factplan.py).
    plan = Column(JSONB, nullable=True)
    recorded_at = Column(DateTime, default=datetime.utcnow)


class FactSnapshot(FactsBase):
    """One host's facts, before or after one deployment."""
    __tablename__ = "fact_snapshots"

    id = Column(Integer, primary_key=True)
    deployment_id = Column(String, ForeignKey("fact_runs.deployment_id", ondelete="CASCADE"),
                           nullable=False, index=True)
    environment = Column(String, nullable=False, index=True)
    phase = Column(String, nullable=False)                     # before | after
    host = Column(String, nullable=False, index=True)
    groups = Column(JSONB, nullable=False, default=list)       # Ansible group_names
    status = Column(String, nullable=False, default="ok")      # ok | unreachable
    # Everything gathered, as ansible_facts presents it (minus FACTS_EXCLUDE).
    facts = Column(JSONB, nullable=True)
    fact_count = Column(Integer, nullable=False, default=0)
    captured_at = Column(DateTime, default=datetime.utcnow, index=True)

    __table_args__ = (
        UniqueConstraint("deployment_id", "phase", "host", name="uq_fact_snapshots_dep_phase_host"),
    )


class FactValue(FactsBase):
    __tablename__ = "fact_values"

    id = Column(BigInteger, primary_key=True)
    snapshot_id = Column(Integer, ForeignKey("fact_snapshots.id", ondelete="CASCADE"), nullable=False)
    path = Column(String, nullable=False)
    value = Column(Text, nullable=False)
    # Expected to differ between any two runs (free memory, uptime): kept out of
    # diffs, graphs and the hierarchy.
    volatile = Column(Boolean, nullable=False, default=False)

    __table_args__ = (
        UniqueConstraint("snapshot_id", "path", name="uq_fact_values_snapshot_path"),
    )


class CheckRun(FactsBase):
    """One Ansible check run (--check --diff) of a change against an environment:
    what the playbook would change, before it does (checkrun.py)."""
    __tablename__ = "check_runs"

    id = Column(Integer, primary_key=True)
    change_id = Column(String, nullable=False, index=True)
    environment = Column(String, nullable=False, index=True)
    source = Column(String, nullable=False)          # log | upload
    source_ref = Column(String, nullable=True)       # CI job URL, file name
    commit_sha = Column(String, nullable=True)
    playbook = Column(String, nullable=True)
    summary = Column(JSONB, nullable=True)           # hosts, changed, ok, failed, ...
    recorded_by = Column(String, nullable=True)
    recorded_at = Column(DateTime, default=datetime.utcnow, index=True)


class CheckResult(FactsBase):
    __tablename__ = "check_results"

    id = Column(BigInteger, primary_key=True)
    check_run_id = Column(Integer, ForeignKey("check_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    host = Column(String, nullable=False)
    task = Column(String, nullable=False)
    role = Column(String, nullable=True)
    module = Column(String, nullable=True)
    status = Column(String, nullable=False)          # changed | ok | skipped | failed | unreachable
    target = Column(String, nullable=True)           # the file, package, service ... it is about
    diff = Column(Text, nullable=True)               # unified diff, capped
    plus = Column(Integer, nullable=False, default=0)
    minus = Column(Integer, nullable=False, default=0)
    message = Column(Text, nullable=True)
