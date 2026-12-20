"""Tables of the governed runner plugin (schema managed by Alembic, migration 0027)."""

from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text

from core.db import Base


class RunnerProposal(Base):
    """One version of a runner's definition: where it runs, which image, which
    environment. Append-only. In force only once a different admin approves it
    (RunnerDecision); a new version of a runner is a new proposal."""
    __tablename__ = "runner_proposals"

    id = Column(Integer, primary_key=True)
    runner_id = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)              # ecs | eks | receptor
    definition = Column(Text, nullable=False)          # canonical JSON (definitions.canonical)
    retire = Column(Integer, nullable=False, default=0)  # 1: proposes taking the runner out of use
    reason = Column(Text, nullable=False)
    proposed_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class RunnerDecision(Base):
    """An admin's decision on a proposal, signed over the proposal's definition.
    Append-only; one per proposal."""
    __tablename__ = "runner_decisions"

    id = Column(Integer, primary_key=True)
    proposal_id = Column(Integer, ForeignKey("runner_proposals.id"), nullable=False, unique=True)
    decision = Column(String, nullable=False)          # approved | rejected
    comment = Column(Text, nullable=True)
    decided_by = Column(String, nullable=False)
    decided_at = Column(DateTime, nullable=False)
    signature = Column(Text, nullable=True)
    __table_args__ = (CheckConstraint("decision IN ('approved', 'rejected')", name="ck_runner_decision"),)


class RunnerLaunch(Base):
    """One start of a runner for one deployment: what was started where, and how it
    ended. The job token is stored only as a hash; the secrets the job needs (the
    state backend's credentials) are encrypted and deleted when the job ends."""
    __tablename__ = "runner_launches"

    id = Column(String, primary_key=True)              # the job id the container uses
    deployment_id = Column(String, nullable=False, index=True)
    runner_id = Column(String, nullable=False, index=True)
    proposal_id = Column(Integer, nullable=False)      # the approved version that ran
    kind = Column(String, nullable=False)
    status = Column(String, nullable=False)            # starting | running | finished | failed | timeout
    token_sha256 = Column(String, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    job = Column(Text, nullable=True)                  # what the container is told to run (no secrets)
    job_secrets = Column(Text, nullable=True)          # encrypted JSON, cleared when the job ends
    source_sha256 = Column(String, nullable=True)      # the archive the container was served
    aws_session = Column(Text, nullable=True)          # JSON: role, session name, assumed role ARN
    external_id = Column(String, nullable=True)        # ECS task ARN or Kubernetes Job name
    task_definition_arn = Column(String, nullable=True)
    image = Column(String, nullable=True)              # image@digest that ran
    exit_code = Column(Integer, nullable=True)
    reported_exit_code = Column(Integer, nullable=True)  # what the job itself reported
    stop_reason = Column(Text, nullable=True)
    log = Column(Text, nullable=True)
    events = Column(Text, nullable=True)               # JSON list: what the job fetched and when
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)
