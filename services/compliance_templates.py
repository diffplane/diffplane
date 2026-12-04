"""The compliance formats release notes are generated in (services.release_notes).

Built-in formats are Markdown files in templates/compliance; admins can add their
own, kept in the database. Every format is filled from the same values: a
placeholder such as [CHANGE_ID] is replaced by what Diffplane has on record. A
repository can name the format its release notes are generated in by default.
"""

import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.models import ComplianceTemplate, RepositoryReleaseTemplate

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "compliance"
DEFAULT = "sox_release_notes"

# key (file name without .md) -> title, description. In the order they are listed.
BUILTIN: Dict[str, Dict[str, str]] = {
    "sox_release_notes": {
        "title": "SOX Section 404 Release Notes",
        "description": "Sarbanes-Oxley change documentation: risk scores, OPA rules, peer approval records and backout tests."},
    "pci_change_log": {
        "title": "PCI DSS 6.5.1 Change Control Record",
        "description": "PCI DSS v4.0 change control: reason, security impact, vulnerability and secret scans, authorization, testing and back-out."},
    "soc2_change_management": {
        "title": "SOC 2 CC8.1 Change Management",
        "description": "AICPA Trust Services Criteria CC8.1: changes authorized, designed, documented, tested, approved and implemented."},
    "iso27001_change_control": {
        "title": "ISO/IEC 27001:2022 A.8.32 Change Management",
        "description": "Annex A 8.32 change record with impact assessment, security testing (8.29), authorization and fall-back."},
    "nist_800_53_cm3": {
        "title": "NIST SP 800-53 CM-3 Configuration Change Control",
        "description": "CM-3 / CM-4 record for FedRAMP and federal systems: impact analysis, testing, approval and audit trail."},
    "hipaa_change_record": {
        "title": "HIPAA Security Rule Change Record",
        "description": "Change to systems handling ePHI: risk analysis, evaluation after the change, authorization and audit controls."},
    "dora_ict_change": {
        "title": "DORA ICT Change Management",
        "description": "EU Digital Operational Resilience Act Art. 9(4)(e): ICT change recorded, risk-assessed, tested, approved, with fallback."},
    "itil_change_record": {
        "title": "ITIL 4 Normal Change Record",
        "description": "Request for change through assessment, change authority, deployment and remediation plan."},
}

# What each placeholder is filled with (services.release_notes.build_content).
PLACEHOLDERS: Dict[str, str] = {
    "CHANGE_ID": "Diffplane change ID",
    "DATE": "Date the notes are generated (UTC)",
    "ENVIRONMENT": "Target environment(s)",
    "REQUESTER": "Author of the change",
    "SYSTEM": "Project / repository",
    "COMMIT": "Commit the change is for",
    "MERGE_REQUEST": "The merge request, or the whole release branch",
    "COMMIT_RANGE": "Commits since the latest tag: count, branch and tag",
    "COMMITS": "List of those commits",
    "RISK_SCORE": "Risk score",
    "RISK_LEVEL": "Risk level",
    "IMPACT": "Plan impact (add / change / destroy)",
    "SECURITY": "Security scan result",
    "POLICY_CHECKS": "OPA policy decision (several lines)",
    "TEST_STATUS": "Pipeline / test result",
    "PEER_REVIEW": "Approvals collected per environment",
    "DEPLOYMENTS": "Deployments so far",
    "ROLLBACK_TESTED": "Whether a rollback was done successfully",
    "SIGN_OFF_ROLES": "Roles that must sign with a security key",
}

# [UPPER_CASE] of two or more characters: "[x]" checkboxes are left alone.
PLACEHOLDER_RE = re.compile(r"\[([A-Z][A-Z0-9_]+)\]")
MAX_CONTENT = 100_000


def placeholders_in(content: str) -> List[str]:
    return sorted(set(PLACEHOLDER_RE.findall(content)))


def check_content(content: str) -> None:
    """Raises ValueError when the text cannot be a template."""
    if not content or not content.strip():
        raise ValueError("The template is empty")
    if len(content) > MAX_CONTENT:
        raise ValueError(f"The template is longer than {MAX_CONTENT} characters")
    unknown = [p for p in placeholders_in(content) if p not in PLACEHOLDERS]
    if unknown:
        raise ValueError("Unknown placeholder(s): " + ", ".join(f"[{p}]" for p in unknown)
                         + ". Available: " + ", ".join(f"[{p}]" for p in PLACEHOLDERS))


def _builtin_content(key: str) -> str:
    return (TEMPLATE_DIR / f"{key}.md").read_text(encoding="utf-8")


def _custom(db, key: str) -> Optional[ComplianceTemplate]:
    if db is None:
        return None
    return db.query(ComplianceTemplate).filter(ComplianceTemplate.key == key).first()


def exists(db, key: str) -> bool:
    return key in BUILTIN or _custom(db, key) is not None


def content(db, key: str) -> str:
    """The text of a template; LookupError when there is none of that name."""
    if key in BUILTIN:
        return _builtin_content(key)
    row = _custom(db, key)
    if row is None:
        raise LookupError(f"Unknown template {key!r}")
    return row.content


def title(db, key: Optional[str], document: Optional[str] = None) -> Optional[str]:
    """The template's title; for a deleted one, the first heading of the
    document generated from it (else the key)."""
    if not key:
        return None
    if key in BUILTIN:
        return BUILTIN[key]["title"]
    row = _custom(db, key)
    if row:
        return row.title
    heading = next((line[2:].strip() for line in (document or "").splitlines() if line.startswith("# ")), None)
    return f"{heading or key} (template deleted)"


def list_all(db) -> List[Dict[str, Any]]:
    out = [{"key": k, **meta, "builtin": True, "content": _builtin_content(k)} for k, meta in BUILTIN.items()]
    for row in db.query(ComplianceTemplate).order_by(ComplianceTemplate.title).all():
        out.append(describe(row))
    return out


def describe(row: ComplianceTemplate) -> Dict[str, Any]:
    return {"key": row.key, "title": row.title, "description": row.description or "", "builtin": False,
            "content": row.content, "created_by": row.created_by,
            "created_at": row.created_at and row.created_at.isoformat(),
            "updated_by": row.updated_by, "updated_at": row.updated_at and row.updated_at.isoformat()}


def _slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:48] or "template"


def create(db, title_: str, description: str, content_: str, username: str) -> ComplianceTemplate:
    title_ = (title_ or "").strip()
    if not title_:
        raise ValueError("The template needs a title")
    check_content(content_)
    base = f"custom_{_slug(title_)}"
    key, n = base, 2
    while exists(db, key):
        key, n = f"{base}_{n}", n + 1
    row = ComplianceTemplate(key=key, title=title_, description=(description or "").strip(), content=content_,
                             created_by=username, updated_by=username)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update(db, key: str, title_: str, description: str, content_: str, username: str) -> ComplianceTemplate:
    if key in BUILTIN:
        raise PermissionError("Built-in templates cannot be changed; customize a copy instead")
    row = _custom(db, key)
    if row is None:
        raise LookupError(f"Unknown template {key!r}")
    title_ = (title_ or "").strip()
    if not title_:
        raise ValueError("The template needs a title")
    check_content(content_)
    row.title, row.description, row.content = title_, (description or "").strip(), content_
    row.updated_by, row.updated_at = username, datetime.utcnow()
    db.commit()
    db.refresh(row)
    return row


def delete(db, key: str) -> ComplianceTemplate:
    if key in BUILTIN:
        raise PermissionError("Built-in templates cannot be deleted")
    row = _custom(db, key)
    if row is None:
        raise LookupError(f"Unknown template {key!r}")
    repos = [r.repository for r in db.query(RepositoryReleaseTemplate)
             .filter(RepositoryReleaseTemplate.template == key).all()]
    if repos:
        raise ValueError("It is the default template of " + ", ".join(repos) + "; choose another default first")
    db.delete(row)
    db.commit()
    return row


# --- per-repository default -------------------------------------------------

def defaults(db) -> Dict[str, str]:
    return {r.repository: r.template for r in db.query(RepositoryReleaseTemplate).all()}


def default_for(db, repository: Optional[str]) -> str:
    """The format a repository's notes are generated in: its default, else SOX."""
    if db is not None and repository:
        row = (db.query(RepositoryReleaseTemplate)
               .filter(RepositoryReleaseTemplate.repository == repository).first())
        if row and exists(db, row.template):
            return row.template
    return DEFAULT


def set_default(db, repository: str, key: Optional[str], username: str) -> Optional[str]:
    """Sets (or with no key, clears) a repository's default. Returns the previous one."""
    repository = (repository or "").strip()
    if not repository:
        raise ValueError("No repository given")
    if key and not exists(db, key):
        raise LookupError(f"Unknown template {key!r}")
    row = (db.query(RepositoryReleaseTemplate)
           .filter(RepositoryReleaseTemplate.repository == repository).first())
    previous = row.template if row else None
    if not key:
        if row:
            db.delete(row)
    else:
        if row is None:
            row = RepositoryReleaseTemplate(repository=repository, template=key)
            db.add(row)
        row.template, row.updated_by, row.updated_at = key, username, datetime.utcnow()
    db.commit()
    return previous
