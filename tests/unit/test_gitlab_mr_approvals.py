"""Approvals given on a GitLab merge request count in Diffplane (plugins.gitlab_cicd.mr_approvals).

The rules under test: only an MR from the release branch at the Change's commit
counts; only approvals given after Diffplane saw that commit; only for a Diffplane
user found by a linked identity or verified work email, who may approve and is not
an author. A counted approval is the user's signed decision, carrying its source.
"""

import asyncio
import base64
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Change, ChangeApproval, VcsIdentity
from plugins.gitlab_cicd import mr_approvals
from services import approvals
from services.user_directory import DirectoryUser, NotFound, UserDirectory, role_from_names, \
    username_from_keycloak_user

HEAD = "a" * 40
SEEN = datetime(2026, 12, 11, 9, 0, 0)


def _key():
    raw = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return base64.b64encode(raw).decode()


@pytest.fixture(autouse=True)
def signing(monkeypatch):
    monkeypatch.delenv("ATTESTATION_SIGNING_KEY", raising=False)
    monkeypatch.delenv("GOVERNANCE_TRUSTED_PUBLIC_KEYS", raising=False)
    monkeypatch.delenv("REQUIRE_GOVERNANCE_SIGNATURES", raising=False)
    monkeypatch.setenv("SIGNER_BACKEND", "local")
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", _key())
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    monkeypatch.setattr(mr_approvals, "_refusals_logged", set())


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for model in (Change, ChangeApproval, VcsIdentity):
        model.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def project(targets=("staging", "production"), gitlab=("staging", "production")):
    return SimpleNamespace(project_id=7, project_path="acme/app", web_url="https://gitlab.test/acme/app",
                           project_metadata={"release_targets": list(targets),
                                             "gitlab_approval_targets": list(gitlab)})


def add_change(db, targets=("staging", "production"), authors=("dev",), seen=SEEN):
    payload = {"source": "gitlab-release-sync", "platform": "gitlab", "project_id": 7, "branch": "release/v1",
               "head_sha": HEAD, "head_seen_at": seen.isoformat() + "Z", "targets": list(targets),
               "authors": [{"username": a} for a in authors]}
    change = Change(id="gitlab-7-release-v1", repository="https://gitlab.test/acme/app",
                    environment=targets[-1], status="pending_review", author="gitlab-sync", risk_score=0,
                    payload=json.dumps(payload))
    db.add(change)
    db.commit()
    return change


MR = {"iid": 42, "source_branch": "release/v1", "target_branch": "main", "sha": HEAD, "state": "opened",
      "web_url": "https://gitlab.test/acme/app/-/merge_requests/42"}


class FakeGitLab:
    def __init__(self, approved_by, mr=None, notes=(), emails=None, sha_after=HEAD):
        self.approved_by = approved_by
        self.mr = mr or MR
        self.notes = list(notes)
        self.emails = emails or {}
        self.sha_after = sha_after

    async def get_merge_request_approvals(self, pid, iid):
        return {"approved_by": self.approved_by}

    async def list_merge_request_notes(self, pid, iid):
        return self.notes

    async def get_merge_request(self, pid, iid):
        return {**self.mr, "sha": self.sha_after}

    async def user_emails(self, user_id):
        return self.emails.get(user_id, [])


class FakeKeycloak:
    """Keycloak's users by email, with their roles; `gitlab` maps a gitlab_username
    attribute to a user's email (an admin-only attribute)."""

    def __init__(self, users, gitlab=None):
        self.users = users
        self.gitlab = gitlab or {}

    async def by_vcs_username(self, platform, external_username, emails):
        email = self.gitlab.get(external_username)
        if email is None:
            raise NotFound(f"no Keycloak user has gitlab_username {external_username}")
        if emails and email not in emails:
            raise NotFound(f"gitlab user {external_username} has another email")
        username, role = self.users[email]
        return DirectoryUser(username=username, role=role, via="keycloak-gitlab_username", email=email)

    async def by_email(self, email):
        if email not in self.users:
            raise NotFound(f"no Keycloak user has the email {email}")
        username, role = self.users[email]
        return DirectoryUser(username=username, role=role, via="keycloak-email", email=email)

    async def role_of(self, username):
        for name, role in self.users.values():
            if name == username:
                return role
        raise NotFound(username)


class Audit:
    def __init__(self):
        self.success, self.denied = [], []

    def log_success(self, **kw):
        self.success.append(kw)

    def log_denial(self, **kw):
        self.denied.append(kw)


def approval(uid, username, minutes_after_seen=5):
    return {"user": {"id": uid, "username": username},
            "approved_at": (SEEN + timedelta(minutes=minutes_after_seen)).isoformat() + "Z"}


def run(db, client, directory, proj=None, audit=None):
    audit = audit or Audit()
    results = asyncio.run(mr_approvals.import_for_change(db, audit, proj or project(), client, directory,
                                                         "gitlab-7-release-v1", [MR]))
    return results, audit


def directory(db, users=None, basic=None, gitlab=None):
    return UserDirectory(db, keycloak=FakeKeycloak(users or {}, gitlab), basic_users=basic or {})


# --- pure parts ---------------------------------------------------------------------

def test_only_mrs_from_the_release_branch_at_its_head_review_the_release():
    mrs = [MR, {**MR, "iid": 1, "source_branch": "feature/x", "target_branch": "release/v1"},
           {**MR, "iid": 2, "sha": "b" * 40}]
    assert [m["iid"] for m in mr_approvals.release_mrs(mrs, "release/v1", HEAD)] == [42]


def test_approval_time_from_the_api_or_the_users_latest_approval_note():
    notes = [{"system": True, "body": "approved this merge request", "author": {"id": 2},
              "created_at": "2026-12-11T09:03:00Z"},
             {"system": True, "body": "approved this merge request", "author": {"id": 2},
              "created_at": "2026-12-11T09:07:00Z"},
             {"system": False, "body": "approved this merge request", "author": {"id": 3},
              "created_at": "2026-12-11T09:09:00Z"}]   # a comment, not GitLab's note
    times = mr_approvals.approval_times(
        {"approved_by": [approval(1, "ann"), {"user": {"id": 2}}, {"user": {"id": 3}}]}, notes)
    assert times[1] == SEEN + timedelta(minutes=5)
    assert times[2] == datetime(2026, 12, 11, 9, 7)
    assert times[3] is None


def test_off_unless_targets_are_chosen():
    assert mr_approvals.approval_targets(project(gitlab=())) == []
    # Only release targets, in promotion order.
    assert mr_approvals.approval_targets(project(gitlab=("production", "qa", "staging"))) == ["staging", "production"]


def test_keycloak_roles_and_names_as_at_login():
    assert role_from_names(["offline_access", "Editor"]) == "editor"
    assert role_from_names(["editor", "admin"]) == "admin"
    assert role_from_names([]) == "viewer"
    user = {"id": "u-1", "username": "ann", "email": "ann@corp.example", "attributes": {"emp": ["E7"]}}
    assert username_from_keycloak_user(user, "preferred_username") == "ann"
    assert username_from_keycloak_user(user, "email") == "ann@corp.example"
    assert username_from_keycloak_user(user, "sub") == "u-1"
    assert username_from_keycloak_user(user, "emp") == "E7"


def test_the_source_is_signed_and_old_records_are_unchanged():
    change = Change(id="C", repository="r", environment="production", author="x", payload="{}")
    row = ChangeApproval(change_id="C", approver="ann", approver_role="editor", decision="approved",
                         environment="production", subject_hash=approvals.subject_hash(change),
                         created_at=datetime(2026, 1, 1))
    assert "source" not in approvals.decision_record(row)
    row.source = "gitlab:acme/app!42"
    approvals.sign_decision(row)
    assert approvals.decision_is_authentic(row, approvals.subject_hash(change))
    row.source = "gitlab:acme/app!43"   # claiming another MR breaks the signature
    assert not approvals.decision_is_authentic(row, approvals.subject_hash(change))


# --- the import -----------------------------------------------------------------------

def test_approvals_by_work_email_count_signed_for_each_chosen_target(db):
    add_change(db)
    client = FakeGitLab([approval(1, "ann.gl"), approval(2, "bob.gl")],
                        emails={1: ["ann@corp.example"], 2: ["bob@corp.example"]})
    results, audit = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor"),
                                                    "bob@corp.example": ("bob", "admin")}))
    assert sum(r["counted"] for r in results) == 4   # two people, two targets
    change = db.query(Change).one()
    states = asyncio.run(approvals.target_states(db, change))
    assert all(s["approved"] and s["approved_by"] == ["ann", "bob"] for s in states)
    assert change.status == "approved"
    rows = db.query(ChangeApproval).all()
    assert {r.source for r in rows} == {"gitlab:acme/app!42"}
    assert all(r.signature and r.commit_sha == HEAD for r in rows)
    assert "Approved in GitLab by @ann.gl on !42" in rows[0].comment
    assert audit.success[0]["details"]["matched_by"] == "keycloak-email"
    # Importing again adds nothing: they are approved already.
    results, _ = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor"),
                                                "bob@corp.example": ("bob", "admin")}))
    assert not any(r["counted"] for r in results)
    assert db.query(ChangeApproval).count() == 4


def test_only_the_chosen_targets_take_gitlab_approvals(db):
    add_change(db)
    client = FakeGitLab([approval(1, "ann.gl")], emails={1: ["ann@corp.example"]})
    run(db, client, directory(db, {"ann@corp.example": ("ann", "editor")}), proj=project(gitlab=("staging",)))
    assert {r.environment for r in db.query(ChangeApproval)} == {"staging"}


def test_an_approval_from_before_diffplane_saw_the_commit_is_refused_and_audited(db):
    add_change(db)
    client = FakeGitLab([approval(1, "ann.gl", minutes_after_seen=-1)], emails={1: ["ann@corp.example"]})
    results, audit = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor")}))
    assert not results[0]["counted"] and "before Diffplane saw commit" in results[0]["reason"]
    assert db.query(ChangeApproval).count() == 0
    assert "approve again in GitLab" in audit.denied[0]["reason"]
    # Refusals are audited once, not every sync.
    _, audit2 = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor")}))
    assert audit2.denied == []


def test_a_push_between_the_reads_imports_nothing(db):
    add_change(db)
    client = FakeGitLab([approval(1, "ann.gl")], emails={1: ["ann@corp.example"]}, sha_after="c" * 40)
    results, _ = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor")}))
    assert results == [] and db.query(ChangeApproval).count() == 0


def test_authors_viewers_and_unknown_accounts_do_not_count(db):
    add_change(db, authors=("dev",))
    client = FakeGitLab([approval(1, "dev.gl"), approval(2, "vic.gl"), approval(3, "stranger")],
                        emails={1: ["dev@corp.example"], 2: ["vic@corp.example"], 3: ["x@elsewhere.example"]})
    results, audit = run(db, client, directory(db, {"dev@corp.example": ("dev", "editor"),
                                                    "vic@corp.example": ("vic", "viewer")}))
    reasons = " | ".join(r["reason"] for r in results)
    assert "dev is an author of this release" in reasons
    assert "vic is a viewer in Diffplane" in reasons
    assert "no Keycloak user has the email x@elsewhere.example" in reasons
    assert db.query(ChangeApproval).count() == 0
    assert len(audit.denied) == 3


def test_a_same_named_account_is_not_enough_but_a_linked_identity_is(db):
    add_change(db)
    client = FakeGitLab([approval(1, "ann")])   # no email visible
    results, _ = run(db, client, directory(db, {}, basic={}))
    assert not results[0]["counted"]
    db.add(VcsIdentity(platform="gitlab", external_username="ann", diffplane_username="ann.local"))
    db.commit()
    basic = {"ann.local": SimpleNamespace(role="editor")}
    results, audit = run(db, client, UserDirectory(db, keycloak=None, basic_users=basic))
    assert all(r["counted"] for r in results)
    assert {r.approver for r in db.query(ChangeApproval)} == {"ann.local"}
    assert audit.success[0]["details"]["matched_by"] == "vcs-identity"


def test_a_later_rejection_in_diffplane_stands(db):
    change = add_change(db, targets=("production",))
    row = ChangeApproval(change_id=change.id, approver="ann", approver_role="editor", decision="rejected",
                         commit_sha=HEAD, environment="production", subject_hash=approvals.subject_hash(change),
                         created_at=SEEN + timedelta(minutes=10))
    approvals.sign_decision(row)
    db.add(row)
    db.commit()
    client = FakeGitLab([approval(1, "ann.gl", minutes_after_seen=5)], emails={1: ["ann@corp.example"]})
    results, _ = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor")}),
                     proj=project(targets=("production",), gitlab=("production",)))
    assert results[0]["reason"] == "already decided in Diffplane"
    assert db.query(ChangeApproval).count() == 1


def test_the_sync_records_when_it_first_saw_each_commit(db):
    from plugins.gitlab_cicd.release_sync import _upsert_change

    proj = SimpleNamespace(project_id=7, project_path="acme/app", web_url="https://gitlab.test/acme/app",
                           project_metadata={})

    def payload(sha):
        return {"source": "gitlab-release-sync", "branch": "release/v1", "head_sha": sha, "targets": ["production"]}

    audit = Audit()
    first = payload(HEAD)
    assert _upsert_change(db, audit, proj, first) == "created"
    seen = first["head_seen_at"]
    again = payload(HEAD)
    assert _upsert_change(db, audit, proj, again) is None       # nothing changed, the time is kept
    assert again["head_seen_at"] == seen
    moved = payload("b" * 40)
    assert _upsert_change(db, audit, proj, moved) == "updated"
    assert moved["head_seen_at"] >= seen
    stored = json.loads(db.query(Change).one().payload)
    assert stored["head_sha"] == "b" * 40 and stored["head_seen_at"] == moved["head_seen_at"]


def test_the_gitlab_username_on_the_keycloak_account_matches_without_a_visible_email(db):
    add_change(db, targets=("production",))
    client = FakeGitLab([approval(1, "ann.gl")])   # the token cannot see emails
    results, audit = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor")},
                                               gitlab={"ann.gl": "ann@corp.example"}),
                         proj=project(targets=("production",), gitlab=("production",)))
    assert results[0]["counted"] and results[0]["diffplane_user"] == "ann"
    assert audit.success[0]["details"]["matched_by"] == "keycloak-gitlab_username"


def test_an_attribute_naming_an_account_with_another_email_falls_back_to_the_email(db):
    add_change(db, targets=("production",))
    # ann.gl is on Bob's Keycloak account, but GitLab shows Ann's email: Ann it is.
    client = FakeGitLab([approval(1, "ann.gl")], emails={1: ["ann@corp.example"]})
    results, _ = run(db, client, directory(db, {"ann@corp.example": ("ann", "editor"),
                                                "bob@corp.example": ("bob", "editor")},
                                           gitlab={"ann.gl": "bob@corp.example"}),
                     proj=project(targets=("production",), gitlab=("production",)))
    assert results[0]["counted"] and results[0]["diffplane_user"] == "ann"
