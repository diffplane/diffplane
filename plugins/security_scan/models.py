"""Tables of the security scan plugin (schema managed by Alembic, migrations 0013, 0016 and 0017)."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from core.db import Base


class SecurityScan(Base):
    """One security result for one commit: a CI job's report, a scan by the
    plugin's own scanner, or an uploaded report."""
    __tablename__ = "security_scans"

    id = Column(Integer, primary_key=True)
    gitlab_project_id = Column(BigInteger, nullable=True, index=True)
    commit_sha = Column(String, nullable=False, index=True)
    ref = Column(String, nullable=True)
    source = Column(String, nullable=False)        # gitlab-ci | scanner | upload
    tool = Column(String, nullable=False)          # KICS, Trivy, Semgrep, ...
    tool_version = Column(String, nullable=True)
    pipeline_id = Column(BigInteger, nullable=True)
    job_id = Column(BigInteger, nullable=True)
    job_name = Column(String, nullable=True)
    report_name = Column(String, nullable=True)
    web_url = Column(String, nullable=True)
    # The default branch's latest scan: what "usual" means for the repository.
    is_baseline = Column(Boolean, default=False, nullable=False)
    status = Column(String, nullable=False, default="completed")  # completed | failed
    error = Column(Text, nullable=True)
    # Packages the scanner saw (ecosystem, name, version), re-checked against OSV.
    packages = Column(JSONB(none_as_null=True), nullable=True)
    finding_count = Column(Integer, default=0)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    findings = relationship("SecurityFinding", back_populates="scan", cascade="all, delete-orphan")


class SecurityFinding(Base):
    __tablename__ = "security_findings"

    id = Column(Integer, primary_key=True)
    scan_id = Column(Integer, ForeignKey("security_scans.id", ondelete="CASCADE"), nullable=False, index=True)
    fingerprint = Column(String, nullable=False, index=True)
    tool = Column(String, nullable=False)
    rule_id = Column(String, nullable=True)
    title = Column(String, nullable=False)
    severity = Column(String, nullable=False, index=True)
    category = Column(String, nullable=False)       # vulnerability | misconfiguration | secret | sast
    location = Column(String, nullable=True)
    cves = Column(JSONB, nullable=False, default=list)
    cwes = Column(JSONB, nullable=True)             # CWE-<n>, where the tool gives them (migration 0017)
    package = Column(String, nullable=True)
    installed_version = Column(String, nullable=True)
    fixed_version = Column(String, nullable=True)
    help_url = Column(String, nullable=True)
    description = Column(Text, nullable=True)

    scan = relationship("SecurityScan", back_populates="findings")


class SecurityAdvisory(Base):
    """What official sources say about a CVE: CISA KEV (exploited in the wild),
    Exploit-DB (public exploit), EPSS (exploit probability). A local copy,
    refreshed by the plugin; never edited by hand."""
    __tablename__ = "security_advisories"

    id = Column(Integer, primary_key=True)
    source = Column(String, nullable=False)         # kev | exploitdb | epss | osv
    cve_id = Column(String, nullable=False)
    ref_id = Column(String, nullable=False, default="")   # Exploit-DB id, OSV id; "" for KEV/EPSS
    title = Column(String, nullable=True)
    published_at = Column(DateTime, nullable=True)  # KEV dateAdded, Exploit-DB date_published
    url = Column(String, nullable=True)
    score = Column(Float, nullable=True)            # EPSS probability
    data = Column(JSONB, nullable=True)
    fetched_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("source", "cve_id", "ref_id", name="uq_security_advisories_source_cve_ref"),
        Index("ix_security_advisories_cve", "cve_id"),
        Index("ix_security_advisories_source_published", "source", "published_at"),
    )


class SecurityFeedStatus(Base):
    __tablename__ = "security_feed_status"

    source = Column(String, primary_key=True)
    refreshed_at = Column(DateTime, nullable=True)
    entries = Column(Integer, default=0)
    error = Column(Text, nullable=True)


class SecurityMitigation(Base):
    """A decision that a finding is not to be held against a repository's commits:
    a false positive, a compensating control, or an accepted risk (migration 0016).

    Proposed by an editor, decided by a security approver who is not the proposer.
    It applies to the finding's fingerprint in one repository, so it follows the
    finding from commit to commit and lapses when the finding changes (a new
    package version is a new fingerprint). Accepted risks and compensating controls
    expire (false positives too); a mitigation is a decision to revisit, not a fix."""
    __tablename__ = "security_mitigations"

    id = Column(Integer, primary_key=True)
    gitlab_project_id = Column(BigInteger, nullable=False, index=True)
    fingerprint = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)          # false_positive | compensating_control | accepted_risk
    reason = Column(Text, nullable=False)
    # The finding as it was when proposed, so the decision reads on its own later.
    tool = Column(String, nullable=True)
    title = Column(String, nullable=True)
    severity = Column(String, nullable=True)
    category = Column(String, nullable=True)
    cves = Column(JSONB, nullable=False, default=list)
    package = Column(String, nullable=True)
    location = Column(String, nullable=True)
    # The worst view of the finding when proposed (any source): severity above is the
    # highest reported; with these, a mitigation does not cover a finding later seen
    # worse (mitigations.covers). Needs a migration adding the three columns.
    known_exploited = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    public_exploit = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    sources = Column(JSONB, nullable=True)         # [{source, tool, severity, uploaded_by}]
    status = Column(String, nullable=False, default="proposed")  # proposed | approved | rejected | revoked
    expires_at = Column(DateTime, nullable=True)
    proposed_by = Column(String, nullable=False)
    proposed_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    change_id = Column(String, nullable=True)      # where it was proposed from
    decided_by = Column(String, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    decision_comment = Column(Text, nullable=True)
    revoked_by = Column(String, nullable=True)
    revoked_at = Column(DateTime, nullable=True)

    __table_args__ = (
        # One open (proposed or approved) mitigation per finding and repository.
        Index("uq_security_mitigations_open", "gitlab_project_id", "fingerprint", unique=True,
              postgresql_where=text("status IN ('proposed', 'approved')")),
    )


class SecurityApprover(Base):
    """Who may approve mitigations: a role an admin assigns by name, apart from
    viewer/editor/admin, so deciding about risk is not just a matter of rank."""
    __tablename__ = "security_approvers"

    username = Column(String, primary_key=True)
    added_by = Column(String, nullable=False)
    added_at = Column(DateTime, default=datetime.utcnow, nullable=False)
