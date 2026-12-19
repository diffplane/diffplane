"""Core domain ORM models.

These are the entities plugins legitimately need to reference (a Terraform
execution links to a Change, for instance). Keeping them here means a plugin can
import a model without importing the application.
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, ForeignKey, Integer, String, DateTime, Text, UniqueConstraint, event
from sqlalchemy.orm.base import NO_VALUE, NEVER_SET

from core.db import Base


class Change(Base):
    __tablename__ = "changes"

    id = Column(String, primary_key=True)
    repository = Column(String, nullable=False, index=True)
    environment = Column(String, nullable=False, index=True)
    status = Column(String, nullable=False, index=True)
    # Who authored the change: always the person who submitted it, and fixed once
    # set. Changing it would let someone reassign authorship and approve their own
    # change, so both the ORM (below) and a database trigger (migration 0004) refuse.
    # Nullable because rows predating migration 014 have none; an unknown author
    # means self-approval cannot be verified, which the approval path treats as
    # "cannot verify" rather than "verified".
    author = Column(String, nullable=True, index=True)
    risk_score = Column(Integer, default=0)
    payload = Column(Text, nullable=False)
    last_deployment_id = Column(String, nullable=True)
    deployment_status = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    # When the work was opened: when created, or for a release Change its earliest MR
    # (release sync; None when the branch has no MRs). The list orders by it.
    opened_at = Column(DateTime, nullable=True, index=True, default=datetime.utcnow)



class AuthorImmutableError(ValueError):
    """Raised on an attempt to change a change's recorded author."""


@event.listens_for(Change.author, "set")
def _author_is_fixed(target, value, oldvalue, initiator):
    if oldvalue in (None, NO_VALUE, NEVER_SET) or value == oldvalue:
        return
    raise AuthorImmutableError(
        f"The author of change {target.id} is {oldvalue!r} and cannot be changed"
    )

class ChangeApproval(Base):
    """A single approve/reject decision on a change.

    Four-eyes is counted from distinct people here rather than tracked as a number on
    the change, so the audit question "who approved this, and when" is answerable
    directly.

    Append-only: a person who changes their mind adds a row, and their newest row per
    target is the one in force (services.approvals.latest_per_person). Counting is by
    distinct approver, so one person still supplies at most one approval. The
    database refuses UPDATE and DELETE on this table (migration 0018).

    Each row is bound to the change's subject (what was reviewed) and signed by the
    governance key (core.signer); rows that are unsigned, carry a forged signature or
    were made on an earlier subject are not counted.
    """

    __tablename__ = "change_approvals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    change_id = Column(String, nullable=False, index=True)
    approver = Column(String, nullable=False)
    approver_role = Column(String, nullable=True)
    decision = Column(String, nullable=False)  # approved | rejected
    # The commit the decision was made on, for changes that track one (release
    # branches). A decision on an older commit stays as history but does not count:
    # approving one commit is not approving whatever the branch holds later.
    commit_sha = Column(String, nullable=True)
    # The target the decision is for (services.targets): a release Change deploying
    # to STAGING and PRODUCTION is approved for each separately. For a single-target change,
    # its environment.
    environment = Column(String, nullable=False)
    comment = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    # sha256 of the change's subject when the decision was made (services.approvals).
    subject_hash = Column(String(64), nullable=True)
    # Ed25519 signature over services.approvals.decision_record(row) (core.signer).
    signature = Column(Text, nullable=True)
    # Where the decision was made, when not in Diffplane: "gitlab:<project>!<iid>" for an
    # approval given on a GitLab merge request (plugins.gitlab_cicd.mr_approvals).
    # Covered by the signature when set.
    source = Column(Text, nullable=True)


class Plan(Base):
    __tablename__ = "plans"

    id = Column(Integer, primary_key=True, autoincrement=True)
    change_id = Column(String, nullable=False, index=True)
    plan_type = Column(String, nullable=False, default="terraform")
    plan_output = Column(Text, nullable=False)
    resources_added = Column(Integer, default=0)
    resources_changed = Column(Integer, default=0)
    resources_destroyed = Column(Integer, default=0)
    plan_metadata = Column(Text, nullable=True)  # JSON
    ingested_by = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Deployment(Base):
    __tablename__ = "deployments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    deployment_id = Column(String, unique=True, nullable=False)
    change_id = Column(String, nullable=False, index=True)
    merge_request_iid = Column(Integer, nullable=True)
    project_id = Column(Integer, nullable=True)
    environment = Column(String, nullable=False)
    status = Column(String, nullable=False, default="pending", index=True)
    receptor_job_id = Column(String, nullable=True)
    playbook_name = Column(String, nullable=True)
    inventory = Column(String, nullable=True)
    extra_vars = Column(Text, nullable=True)
    datacenter = Column(String, nullable=True)
    target_node_id = Column(String, nullable=True)
    # The approved commit this deployment is for; the worker refuses to run it once
    # the change's branch has moved on.
    commit_sha = Column(String, nullable=True)
    # How it runs: "ansible" (the original manual Receptor flow, settings in the
    # columns above) or, for a repository with deploy settings, the executor named
    # in executor_config -- a JSON snapshot of the resolved settings and the source
    # repository, recorded at trigger time so the audit trail shows what ran.
    executor = Column(String, nullable=False, default="ansible", server_default="ansible")
    executor_config = Column(Text, nullable=True)
    triggered_by = Column(String, nullable=False)
    triggered_at = Column(DateTime, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    log_data = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    result_summary = Column(Text, nullable=True)
    # Who asked for it from outside the UI, as JSON: for GitLab CI the project, job,
    # pipeline and GitLab user from the job's verified ID token (api.ci_deploy).
    origin = Column(Text, nullable=True)

    # Work-queue lease. The deployments table *is* the queue: a row in `pending` is
    # unclaimed work, and a worker takes it with SELECT ... FOR UPDATE SKIP LOCKED.
    # Keeping the queue in the same table as the state avoids the usual failure mode
    # of a separate broker, where the row says running and the job no longer exists.
    #
    # heartbeat_at is refreshed while the worker polls. A lease whose heartbeat has
    # gone stale is reclaimable, which is how work is recovered from a worker that
    # died -- without the previous behaviour of marking every in-flight deployment as
    # interrupted at startup regardless of who owned it.
    claimed_by = Column(String, nullable=True, index=True)
    claimed_at = Column(DateTime, nullable=True)
    heartbeat_at = Column(DateTime, nullable=True, index=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")

    # The deployment order: what was authorised to run, signed when it was queued
    # (services.deploy_orders). The worker runs only rows whose order verifies, so a
    # `pending` row inserted directly into the database is refused.
    subject_hash = Column(String(64), nullable=True)
    order_signature = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class DeploymentRecord(Base):
    """The ledger record of one finished deployment (services.deployment_records).

    Append-only (migration 0026 refuses UPDATE and DELETE). `body` is the record as
    canonical JSON, exactly the bytes that were hashed and signed: stored as text so
    nothing (JSONB key order, number formats) can change what verification reads.
    Records form one hash chain in `id` order; each signature also covers the
    previous record's hash, so a record cannot be moved in the chain.
    """

    __tablename__ = "deployment_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    deployment_id = Column(String, nullable=False, unique=True)
    change_id = Column(String, nullable=False, index=True)
    environment = Column(String, nullable=False)
    status = Column(String, nullable=False)
    # When the deployment finished and when the record was sealed (normally the same
    # moment; later when a record is sealed by the sweep after a crash).
    completed_at = Column(DateTime, nullable=True, index=True)
    sealed_at = Column(DateTime, nullable=False, index=True)
    body = Column(Text, nullable=False)
    prev_hash = Column(String(64), nullable=True)
    record_hash = Column(String(64), nullable=False)
    signature = Column(Text, nullable=True)


class DeployConfig(Base):
    """How changes to one repository are deployed (services.deploy_config).

    One row per (repository, environment). environment "*" is the repository's
    default; a named environment overrides it for changes targeting that
    environment. `repository` is matched against Change.repository.
    """

    __tablename__ = "deploy_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    repository = Column(String, nullable=False, index=True)
    environment = Column(String, nullable=False, default="*")
    executor = Column(String, nullable=False)  # ansible | task | terraform | argocd
    settings = Column(Text, nullable=False, default="{}")  # JSON
    updated_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("repository", "environment", name="uq_deploy_configs_repo_env"),
    )


class VcsIdentity(Base):
    """A VCS account linked to a Diffplane user, for four-eyes on synced changes.

    The authors of a release Change are GitLab users (the authors of the MRs merged
    into it). A GitLab username matches the Diffplane user of the same name unless a
    row here maps it to someone else.
    """

    __tablename__ = "vcs_identities"

    id = Column(Integer, primary_key=True, autoincrement=True)
    platform = Column(String, nullable=False, default="gitlab")
    external_username = Column(String, nullable=False)
    diffplane_username = Column(String, nullable=False, index=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("platform", "external_username", name="uq_vcs_identities_platform_user"),
    )


class DeployPermission(Base):
    """Who may deploy (and roll back) changes to one repository.

    One row per (repository, environment); "*" is the default and a named
    environment replaces it for that environment. Without rows, editors and admins
    may deploy, as before.
    """

    __tablename__ = "deploy_permissions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    repository = Column(String, nullable=False, index=True)
    environment = Column(String, nullable=False, default="*")
    min_role = Column(String, nullable=False, default="editor")  # editor | admin
    users = Column(Text, nullable=False, default="[]")  # JSON list; empty = anyone with the role
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("repository", "environment", name="uq_deploy_permissions_repo_env"),
    )


class SecurityKey(Base):
    """A user's hardware security key (FIDO2 / WebAuthn, e.g. a YubiKey).

    Only the public key is kept; the private key never leaves the device. Used to
    sign release notes (services.release_notes).
    """

    __tablename__ = "security_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    credential_id = Column(String, nullable=False, unique=True)   # base64url
    public_key = Column(Text, nullable=False)                     # COSE key, base64url
    sign_count = Column(Integer, nullable=False, default=0)
    aaguid = Column(String, nullable=True)                        # authenticator model id
    attestation_format = Column(String, nullable=True)
    # What the key's attestation certificate says it is (e.g. Yubico). Reported by
    # the key; not checked against the maker's root certificate.
    attestation_subject = Column(String, nullable=True)
    attestation_issuer = Column(String, nullable=True)
    transports = Column(Text, nullable=True)                      # JSON list
    created_at = Column(DateTime, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)


class WebAuthnChallenge(Base):
    """A challenge handed to the browser; used once, within a few minutes."""

    __tablename__ = "webauthn_challenges"

    id = Column(String, primary_key=True)
    username = Column(String, nullable=False, index=True)
    purpose = Column(String, nullable=False)       # register | test | sign
    challenge = Column(String, nullable=False)     # base64url
    context = Column(Text, nullable=True)          # JSON: what is being signed
    expires_at = Column(DateTime, nullable=False)


class ReleaseNotesDocument(Base):
    """A generated release notes document, frozen: signatures are over its SHA-256."""

    __tablename__ = "release_notes_documents"

    id = Column(String, primary_key=True)
    change_id = Column(String, nullable=False, index=True)
    template = Column(String, nullable=False)
    content = Column(Text, nullable=False)
    sha256 = Column(String, nullable=False)
    commit_sha = Column(String, nullable=True)
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("change_id", "sha256", name="uq_release_notes_change_sha"),
    )


class ReleaseNotesSignature(Base):
    """One sign-off (Developer, QA/Verifier, Compliance Officer) made with a
    security key. Everything needed to verify it again, offline, is kept here,
    including the public key (the key may be removed from Diffplane later)."""

    __tablename__ = "release_notes_signatures"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(String, ForeignKey("release_notes_documents.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    role = Column(String, nullable=False)
    username = Column(String, nullable=False)
    key_name = Column(String, nullable=True)
    credential_id = Column(String, nullable=False)
    public_key = Column(Text, nullable=False)
    aaguid = Column(String, nullable=True)
    attestation_subject = Column(String, nullable=True)
    nonce = Column(String, nullable=False)
    authenticator_data = Column(Text, nullable=False)   # base64url
    client_data_json = Column(Text, nullable=False)     # base64url
    signature = Column(Text, nullable=False)            # base64url
    user_verified = Column(Boolean, nullable=False, default=False)   # PIN or biometric
    sign_count = Column(Integer, nullable=True)
    signed_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("document_id", "role", name="uq_release_notes_signatures_doc_role"),
        UniqueConstraint("document_id", "username", name="uq_release_notes_signatures_doc_user"),
    )


class ComplianceTemplate(Base):
    """A compliance format added by an admin, next to the built-in ones in
    templates/compliance (services.compliance_templates). Documents generated
    from it keep their own copy of the text, so editing or deleting it never
    changes a document already generated or signed."""

    __tablename__ = "compliance_templates"

    key = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    content = Column(Text, nullable=False)
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class RepositoryReleaseTemplate(Base):
    """The compliance format a repository's release notes are generated in by
    default. `repository` is matched against Change.repository."""

    __tablename__ = "repository_release_templates"

    repository = Column(String, primary_key=True)
    template = Column(String, nullable=False)
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
