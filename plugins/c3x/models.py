"""Tables of the c3x plugin (schema managed by Alembic, migrations 0023 and 0024)."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB

from core.db import Base


class CostEstimate(Base):
    """One cost estimate of one change, kept as evidence: the figures decided on and
    the c3x JSON they came from. Failed attempts are kept too, with the reason, so
    "cost unavailable" can always be explained. Named for what it holds, not the
    tool (`tool` says which), so another estimator can write here too."""
    __tablename__ = "cost_estimates"

    id = Column(Integer, primary_key=True)
    change_id = Column(String, nullable=False, index=True)
    # What was estimated: the change's subject (services.approvals.subject_hash) and
    # commit at the time. An estimate for an earlier subject is not used.
    subject_hash = Column(String, nullable=True)
    commit_sha = Column(String, nullable=True)
    status = Column(String, nullable=False)          # completed | failed
    error = Column(Text, nullable=True)
    source = Column(String, nullable=False)          # estimate | terraform_executor
    # What was planned: "repository" (the change's commit) or "executor-config"
    # (the configuration bundled with the executor).
    config_source = Column(String, nullable=True)
    # The OpenTofu workspace the plan ran in (migration 0024): picks the cost rule.
    workspace = Column(String, nullable=True)
    tool = Column(String, nullable=False, default="c3x")
    tool_version = Column(String, nullable=True)
    currency = Column(String, nullable=True)
    total_monthly_cost = Column(Numeric(14, 2), nullable=True)
    past_total_monthly_cost = Column(Numeric(14, 2), nullable=True)
    diff_monthly_cost = Column(Numeric(14, 2), nullable=True)
    caveat_count = Column(Integer, nullable=True)
    # `c3x diff --baseline` against the last approved change for the same repository
    # and environment, when there was one.
    compared_to_change_id = Column(String, nullable=True)
    diff_vs_previous_monthly_cost = Column(Numeric(14, 2), nullable=True)
    summary = Column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    raw = Column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    raw_sha256 = Column(String, nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (Index("ix_cost_estimates_change_created", "change_id", "created_at"),)


class CostPolicyProposal(Base):
    """Values proposed for a cost rule (plugins/c3x/rules.py). Append-only; in force
    only once a different admin approves it (CostPolicyDecision)."""
    __tablename__ = "cost_policy_proposals"

    id = Column(Integer, primary_key=True)
    # The OpenTofu workspace (tfstate) the rule applies to; NULL: the global rule.
    workspace = Column(String, nullable=True, index=True)
    extra_approver_threshold = Column(Numeric(14, 2), nullable=False)
    far_multiplier = Column(Numeric(6, 2), nullable=False)
    unavailable_requires_approver = Column(Boolean, nullable=False, default=False)
    reason = Column(Text, nullable=False)
    proposed_by = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CostPolicyDecision(Base):
    """An admin's decision on a proposal, signed over the proposal's values.
    Append-only; one per proposal."""
    __tablename__ = "cost_policy_decisions"

    id = Column(Integer, primary_key=True)
    proposal_id = Column(Integer, ForeignKey("cost_policy_proposals.id"), nullable=False, unique=True)
    decision = Column(String, nullable=False)        # approved | rejected
    comment = Column(Text, nullable=True)
    decided_by = Column(String, nullable=False)
    decided_at = Column(DateTime, nullable=False)
    signature = Column(Text, nullable=True)

    __table_args__ = (CheckConstraint("decision IN ('approved', 'rejected')", name="ck_cost_policy_decision"),)
