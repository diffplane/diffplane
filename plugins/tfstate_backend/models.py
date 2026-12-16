"""Tables of the state store (db.py; migrations in plugins/tfstate_backend/migrations).

    tf_workspaces           one Terraform state: lineage, serial, the live version,
                            and the rules for changing it
    tf_state_versions       every version ever written, whole and immutable
    tf_resource_instances   the live version, one row per resource instance
    tf_resource_changes     what each version changed, per instance address
    tf_transactions         a declared piece of work on a workspace: the addresses
                            it may change, the change it belongs to, its base version
    tf_locks                Terraform's locks: whole-state, or a transaction's
    tf_tokens               credentials Terraform's http backend presents

A whole version is kept as written, so what Terraform reads back is byte-for-byte
what it (or a merge) produced; the per-instance rows are derived from it and are
what locking, conflict detection and SQL queries work on.
"""

from datetime import datetime

from sqlalchemy import false
from sqlalchemy import (BigInteger, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)

from .db import BigID, JSONType, StateBase


class Workspace(StateBase):
    __tablename__ = "tf_workspaces"

    name = Column(String(128), primary_key=True)
    lineage = Column(String(64), nullable=True)
    serial = Column(BigInteger, nullable=False, default=0)
    current_version_id = Column(BigInteger, nullable=True)
    # The Diffplane environment this state belongs to: approvals are checked for it.
    environment = Column(String, nullable=True)
    # Writes must come through a transaction (a declared scope); plain whole-state
    # writes from a `terraform apply` with only a token are refused.
    require_transaction = Column(Boolean, nullable=False, default=False)
    # Address patterns that only a transaction belonging to a change approved for
    # `environment` may change.
    protected = Column(JSONType, nullable=False, default=list)
    # Frozen: nothing may write (incident, migration).
    frozen = Column(Boolean, nullable=False, default=False)
    description = Column(Text, nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    deleted_at = Column(DateTime, nullable=True)


class StateVersion(StateBase):
    __tablename__ = "tf_state_versions"

    id = Column(BigID, primary_key=True, autoincrement=True)
    workspace = Column(String(128), ForeignKey("tf_workspaces.name", ondelete="CASCADE"), nullable=False)
    serial = Column(BigInteger, nullable=False)
    lineage = Column(String(64), nullable=False)
    terraform_version = Column(String(32), nullable=True)
    state = Column(JSONType, nullable=False)
    sha256 = Column(String(64), nullable=False)
    # terraform: pushed as is | merge: combined with versions written meanwhile |
    # rollback: an earlier version made live again | import
    source = Column(String(16), nullable=False, default="terraform")
    parent_version_id = Column(BigInteger, nullable=True)
    tx_id = Column(String(36), nullable=True, index=True)
    change_id = Column(String, nullable=True, index=True)
    # The serial the writer sent (differs from `serial` after a merge).
    client_serial = Column(BigInteger, nullable=True)
    summary = Column(JSONType, nullable=False, default=dict)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    __table_args__ = (
        UniqueConstraint("workspace", "serial", name="uq_tf_state_versions_ws_serial"),
        Index("ix_tf_state_versions_ws_id", "workspace", "id"),
    )


class ResourceInstance(StateBase):
    __tablename__ = "tf_resource_instances"

    workspace = Column(String(128), ForeignKey("tf_workspaces.name", ondelete="CASCADE"), primary_key=True)
    address = Column(String(1024), primary_key=True)
    resource_address = Column(String(1024), nullable=False)
    module = Column(String(1024), nullable=True)
    mode = Column(String(16), nullable=False)
    type = Column(String(255), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    provider = Column(String(512), nullable=True)
    index_key = Column(JSONType, nullable=True)
    deposed = Column(String(32), nullable=True)
    status = Column(String(32), nullable=True)
    schema_version = Column(Integer, nullable=True)
    attributes = Column(JSONType, nullable=True)
    sensitive_attributes = Column(JSONType, nullable=False, default=list)
    dependencies = Column(JSONType, nullable=False, default=list)
    create_before_destroy = Column(Boolean, nullable=False, default=False)
    sha256 = Column(String(64), nullable=False)
    # The version that last changed this instance.
    version_id = Column(BigInteger, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ResourceChange(StateBase):
    __tablename__ = "tf_resource_changes"

    id = Column(BigID, primary_key=True, autoincrement=True)
    version_id = Column(BigInteger, ForeignKey("tf_state_versions.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace = Column(String(128), nullable=False)
    address = Column(String(1024), nullable=False)
    mode = Column(String(16), nullable=False, default="managed")
    action = Column(String(8), nullable=False)  # create | update | delete
    tx_id = Column(String(36), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("ix_tf_resource_changes_ws_addr", "workspace", "address"),)


class Transaction(StateBase):
    __tablename__ = "tf_transactions"

    id = Column(String(36), primary_key=True)
    workspace = Column(String(128), ForeignKey("tf_workspaces.name", ondelete="CASCADE"), nullable=False, index=True)
    # open -> committed | aborted | expired
    status = Column(String(16), nullable=False, default="open", index=True)
    scope = Column(JSONType, nullable=False, default=list)
    # The live version when the transaction first locked (or opened, if it never
    # locked): what its writes are compared with.
    base_version_id = Column(BigInteger, nullable=True)
    last_client_serial = Column(BigInteger, nullable=True)
    change_id = Column(String, nullable=True, index=True)
    environment = Column(String, nullable=True)
    # Approved for `environment` when opened, so it may touch protected addresses.
    approved = Column(Boolean, nullable=False, default=False)
    note = Column(Text, nullable=True)
    plan_summary = Column(JSONType, nullable=True)
    # Addresses added to the scope because they depend on what was declared.
    dependents = Column(JSONType, nullable=False, default=list)
    # Why the last write was refused. Terraform prints only the HTTP status.
    last_refusal = Column(JSONType, nullable=True)
    # Opened with base_serial: until its first write, Terraform is served the version
    # its plan was made from (base_version_id), not the live one.
    pinned = Column(Boolean, nullable=False, default=False, server_default=false())
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    closed_at = Column(DateTime, nullable=True)
    closed_by = Column(String, nullable=True)


class Lock(StateBase):
    __tablename__ = "tf_locks"

    id = Column(String(64), primary_key=True)  # Terraform's lock ID
    workspace = Column(String(128), ForeignKey("tf_workspaces.name", ondelete="CASCADE"), nullable=False, index=True)
    tx_id = Column(String(36), ForeignKey("tf_transactions.id", ondelete="CASCADE"), nullable=True)
    info = Column(JSONType, nullable=False, default=dict)  # Terraform's LockInfo, as sent
    holder = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Token(StateBase):
    __tablename__ = "tf_tokens"

    id = Column(String(32), primary_key=True)        # the http backend's username
    secret_sha256 = Column(String(64), nullable=False)
    name = Column(String, nullable=False)
    # Workspace name patterns ('*' matches anything).
    workspaces = Column(JSONType, nullable=False, default=list)
    permission = Column(String(8), nullable=False, default="read")  # read | write
    # A transaction's own credential: valid only for it, and only while it is open.
    tx_id = Column(String(36), ForeignKey("tf_transactions.id", ondelete="CASCADE"), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
