"""Tables of the tfdriftcheck plugin (schema managed by Alembic, migration 0025)."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB

from core.db import Base

_JSON = JSON().with_variant(JSONB(), "postgresql")


class DriftTarget(Base):
    """One OpenTofu workspace to check: what to plan, where, at which commit.

    `deployment` targets are found from the last successful OpenTofu apply of each
    repository, environment, datacenter and workspace (its executor, settings and
    commit), so a target checks exactly what was approved and applied. `manual`
    targets are added by an admin for configurations Diffplane did not deploy, e.g.
    the configuration bundled with an executor. Admins can switch a target off and
    choose its inventory and ignore list; every edit is audited."""
    __tablename__ = "drift_targets"

    id = Column(Integer, primary_key=True)
    key = Column(String, nullable=False, unique=True)
    kind = Column(String, nullable=False)                    # deployment | manual
    name = Column(String, nullable=False)
    # Which changes the drift is reported on (Change.repository / environment).
    repository = Column(String, nullable=False, index=True)
    environment = Column(String, nullable=False)
    datacenter = Column(String, nullable=True)
    workspace = Column(String, nullable=True)
    working_dir = Column(String, nullable=False, default=".")
    executor_id = Column(String, nullable=True)
    variables = Column(_JSON, nullable=True)
    # Where the configuration comes from: the repository at `commit_sha` (source is
    # {"platform", "project_id"}), or none: the executor's bundled configuration.
    source = Column(_JSON, nullable=True)
    commit_sha = Column(String, nullable=True)
    deployment_id = Column(String, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True)
    inventory = Column(_JSON, nullable=True)                 # inventory kinds (inventory.py)
    ignore = Column(_JSON, nullable=True)                    # "type:id" glob patterns
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, nullable=True)


class DriftCheck(Base):
    """One drift check of one target, kept as evidence (append-only, like the audit
    log): what was planned, the exit code, the drifted resources (values marked
    sensitive masked by the executor), the resources found outside every known state,
    and the change the drift was reported on. Failed checks are kept with the reason;
    they never count as drift, nor as being in sync."""
    __tablename__ = "drift_checks"

    id = Column(Integer, primary_key=True)
    target_id = Column(Integer, nullable=False, index=True)
    target_key = Column(String, nullable=False)
    repository = Column(String, nullable=False)
    environment = Column(String, nullable=False)
    workspace = Column(String, nullable=True)
    executor_id = Column(String, nullable=True)
    commit_sha = Column(String, nullable=True)
    status = Column(String, nullable=False)                  # in_sync | drift | error
    exit_code = Column(Integer, nullable=True)
    error = Column(Text, nullable=True)
    drifted_count = Column(Integer, nullable=False, default=0)
    unmanaged_count = Column(Integer, nullable=False, default=0)
    findings = Column(_JSON, nullable=True)
    unmanaged = Column(_JSON, nullable=True)
    # Identities of the resources in this workspace's state, so other targets' checks
    # do not report them as unmanaged.
    managed = Column(_JSON, nullable=True)
    inventory_kinds = Column(_JSON, nullable=True)
    inventory_error = Column(Text, nullable=True)
    fingerprint = Column(String, nullable=True)
    change_id = Column(String, nullable=True, index=True)
    log = Column(Text, nullable=True)
    triggered_by = Column(String, nullable=False)            # schedule | <username>
    started_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_drift_checks_target_created", "target_id", "created_at"),)
