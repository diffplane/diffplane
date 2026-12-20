"""Records that grant authority must not be forgeable from the database alone.

Approvals, deployment orders and audit checkpoints are signed with the governance key
(core.signer) and only count when the signature verifies against a *trusted* key.
These tests are mostly negative: rows that were inserted, edited or replayed by
someone without the key, and what the system does with them.
"""

import asyncio
import base64
import json
from datetime import datetime
from types import SimpleNamespace

import re

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core import signer
from core.models import Change, ChangeApproval, Deployment
from services import approvals, deploy_orders


def _new_key():
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                            serialization.NoEncryption())
    return base64.b64encode(raw).decode()


@pytest.fixture
def signing(monkeypatch):
    monkeypatch.delenv("ATTESTATION_SIGNING_KEY", raising=False)
    monkeypatch.delenv("GOVERNANCE_TRUSTED_PUBLIC_KEYS", raising=False)
    monkeypatch.delenv("REQUIRE_GOVERNANCE_SIGNATURES", raising=False)
    monkeypatch.setenv("SIGNER_BACKEND", "local")
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", _new_key())
    # Production: the protections under test are development features elsewhere.
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")


def _change(**payload):
    return Change(id="CHG-1", repository="infra", environment="production", status="approved",
                  author="alice", payload=json.dumps(payload))


def _decision(change, approver, decision="approved", sign=True, **overrides):
    row = ChangeApproval(change_id=change.id, approver=approver, approver_role="editor", decision=decision,
                         commit_sha=approvals.change_commit(change), environment=change.environment,
                         subject_hash=approvals.subject_hash(change))
    for k, v in overrides.items():
        setattr(row, k, v)
    if sign:
        approvals.sign_decision(row)
    else:
        row.created_at = datetime.utcnow()
    return row


# --- signer -----------------------------------------------------------------------

def test_signature_round_trip(signing):
    sig = signer.sign("approval", {"a": 1})
    assert signer.verify("approval", {"a": 1}, sig)


def test_signature_is_bound_to_its_kind(signing):
    """An approval signature cannot be replayed as a deployment order."""
    sig = signer.sign("approval", {"a": 1})
    assert not signer.verify("deployment_order", {"a": 1}, sig)


def test_signature_by_an_untrusted_key_is_rejected(signing, monkeypatch):
    sig = signer.sign("approval", {"a": 1})
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", _new_key())  # the installation's key changed
    assert not signer.verify("approval", {"a": 1}, sig)


def test_retired_key_listed_as_trusted_still_verifies(signing, monkeypatch):
    sig = signer.sign("approval", {"a": 1})
    old_public = signer.trusted_public_keys()[0]
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", _new_key())
    monkeypatch.setenv("GOVERNANCE_TRUSTED_PUBLIC_KEYS", old_public)
    assert signer.verify("approval", {"a": 1}, sig)


def test_signatures_are_required_once_a_key_exists(signing):
    assert signer.required()


def test_production_requires_signatures_even_without_a_key(monkeypatch):
    for name in ("GOVERNANCE_SIGNING_KEY", "ATTESTATION_SIGNING_KEY", "REQUIRE_GOVERNANCE_SIGNATURES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    monkeypatch.setenv("SIGNER_BACKEND", "local")
    assert not signer.enabled() and signer.required()


@pytest.mark.parametrize("env", ["", "dev", "DEV", "test", "STAGING"])
def test_outside_production_signatures_are_optional(monkeypatch, env):
    monkeypatch.delenv("REQUIRE_GOVERNANCE_SIGNATURES", raising=False)
    monkeypatch.setenv("DIFFPLANE_ENV", env)
    assert not signer.required()
    monkeypatch.setenv("REQUIRE_GOVERNANCE_SIGNATURES", "true")
    assert signer.required()


# --- approvals ----------------------------------------------------------------------

def test_a_signed_approval_counts(signing):
    change = _change()
    row = _decision(change, "bob")
    assert approvals.decision_is_authentic(row, approvals.subject_hash(change))


def test_an_approval_inserted_without_a_signature_does_not_count(signing):
    change = _change()
    row = _decision(change, "bob", sign=False)
    assert not approvals.decision_is_authentic(row, approvals.subject_hash(change))


def test_an_approval_edited_after_signing_does_not_count(signing):
    """UPDATE change_approvals SET approver='carol' -- the signature no longer matches."""
    change = _change()
    row = _decision(change, "bob")
    row.approver = "carol"
    assert not approvals.decision_is_authentic(row, approvals.subject_hash(change))


def test_a_rejection_turned_into_an_approval_does_not_count(signing):
    change = _change()
    row = _decision(change, "bob", decision="rejected")
    row.decision = "approved"
    assert not approvals.decision_is_authentic(row, approvals.subject_hash(change))


def test_an_approval_copied_to_another_change_does_not_count(signing):
    change = _change()
    row = _decision(change, "bob")
    other = Change(id="CHG-2", repository="infra", environment="production", status="approved",
                   author="alice", payload="{}")
    row.change_id = other.id
    assert not approvals.decision_is_authentic(row, approvals.subject_hash(other))


def test_changing_what_is_deployed_voids_earlier_approvals(signing):
    """The deploy block is part of the subject: approvals of the old one stop counting."""
    change = _change(deploy={"playbook": "site.yml"})
    row = _decision(change, "bob")
    change.payload = json.dumps({"deploy": {"playbook": "wipe.yml"}})
    assert not approvals.decision_is_authentic(row, approvals.subject_hash(change))


def test_changing_the_title_keeps_approvals(signing):
    change = _change(title="old")
    row = _decision(change, "bob")
    change.payload = json.dumps({"title": "new"})
    assert approvals.decision_is_authentic(row, approvals.subject_hash(change))


def test_a_later_rejection_supersedes_an_approval():
    """Decisions are append-only; each person's newest one per target is in force."""
    t0, t1 = datetime(2026, 1, 1), datetime(2026, 1, 2)
    rows = [SimpleNamespace(approver="bob", decision="approved", environment="production",
                            commit_sha=None, created_at=t0, id=1),
            SimpleNamespace(approver="bob", decision="rejected", environment="production",
                            commit_sha=None, created_at=t1, id=2)]
    assert approvals.current_approvers(rows, None) == set()
    assert approvals.current_rejecters(rows, None) == {"bob"}


def test_one_person_never_counts_twice():
    rows = [SimpleNamespace(approver="bob", decision="approved", environment="production",
                            commit_sha=None, created_at=datetime(2026, 1, d), id=d) for d in (1, 2, 3)]
    assert approvals.current_approvers(rows, None) == {"bob"}


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *a):
        return self

    def all(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _DB:
    def __init__(self, decisions):
        self.decisions = decisions

    def query(self, model):
        return _Rows(self.decisions if model is ChangeApproval else [])


def test_status_approved_alone_does_not_make_a_change_deployable(signing, monkeypatch):
    """UPDATE changes SET status='approved' must not be enough: signed decisions are counted."""
    monkeypatch.setattr(approvals.core_policy, "get_opa_client", lambda: None)
    change = _change()
    forged = [_decision(change, "bob", sign=False), _decision(change, "carol", sign=False)]
    assert not asyncio.run(approvals.is_approved_for(_DB(forged), change, "production"))
    genuine = [_decision(change, "bob"), _decision(change, "carol")]
    assert asyncio.run(approvals.is_approved_for(_DB(genuine), change, "production"))


def test_the_author_approving_still_does_not_count(signing, monkeypatch):
    monkeypatch.setattr(approvals.core_policy, "get_opa_client", lambda: None)
    change = _change()
    rows = [_decision(change, "alice"), _decision(change, "carol")]
    assert not asyncio.run(approvals.is_approved_for(_DB(rows), change, "production"))


# --- deployment orders ---------------------------------------------------------------

def _deployment(**kw):
    d = Deployment(deployment_id="dep-1", change_id="CHG-1", environment="production", executor="ansible",
                   playbook_name="site.yml", inventory="production.ini", triggered_by="bob",
                   subject_hash="h", extra_vars=None)
    for k, v in kw.items():
        setattr(d, k, v)
    return d


def test_a_signed_order_is_authentic(signing):
    d = _deployment()
    deploy_orders.sign_order(d)
    assert deploy_orders.order_is_authentic(d)


def test_a_row_inserted_into_the_queue_is_not_run(signing):
    assert not deploy_orders.order_is_authentic(_deployment())


@pytest.mark.parametrize("field, value", [
    ("playbook_name", "wipe.yml"), ("inventory", "all.ini"), ("environment", "staging"),
    ("extra_vars", '{"x": 1}'), ("target_node_id", "other"), ("commit_sha", "abc"),
])
def test_an_order_edited_in_the_database_is_not_run(signing, field, value):
    d = _deployment()
    deploy_orders.sign_order(d)
    setattr(d, field, value)
    assert not deploy_orders.order_is_authentic(d)


def test_worker_refuses_a_forged_order_even_for_an_approved_change(signing):
    from services.deployment import deployment_refusal
    d = _deployment()
    reason = asyncio.run(deployment_refusal(_DB([]), d, _change()))
    assert "not queued by Diffplane" in reason


def test_worker_refuses_when_the_change_changed_after_ordering(signing, monkeypatch):
    from services.deployment import deployment_refusal
    change = _change(deploy={"playbook": "site.yml"})
    d = _deployment(subject_hash=approvals.subject_hash(change))
    deploy_orders.sign_order(d)
    change.payload = json.dumps({"deploy": {"playbook": "wipe.yml"}})
    assert "modified" in asyncio.run(deployment_refusal(_DB([]), d, change))


def test_worker_rechecks_approval_for_changes_without_a_commit(signing, monkeypatch):
    """This used to be checked only for commit-bound changes."""
    from services.deployment import deployment_refusal
    monkeypatch.setattr(approvals.core_policy, "get_opa_client", lambda: None)
    change = _change()
    d = _deployment(subject_hash=approvals.subject_hash(change))
    deploy_orders.sign_order(d)
    assert "not approved" in asyncio.run(deployment_refusal(_DB([]), d, change))
    rows = [_decision(change, "bob"), _decision(change, "carol")]
    assert asyncio.run(deployment_refusal(_DB(rows), d, change)) == ""


def test_a_signed_rollback_runs_without_a_fresh_approval(signing):
    from services.deployment import deployment_refusal
    d = _deployment(deployment_id="dep-rb-1")
    deploy_orders.sign_order(d)
    assert asyncio.run(deployment_refusal(_DB([]), d, _change())) == ""


def test_a_rollback_still_waits_for_its_deployment_window(signing, monkeypatch):
    """A rollback can deploy an earlier commit; a change freeze applies to it too."""
    from core import policy as core_policy
    from services.deployment import deployment_refusal

    class Frozen:
        async def check_deployment_window(self, input_data):
            return {"allow": False, "deny": ["production is frozen"]}

    monkeypatch.setattr(core_policy, "get_opa_client", lambda: Frozen())
    d = _deployment(deployment_id="dep-rb-1")
    deploy_orders.sign_order(d)
    assert "frozen" in asyncio.run(deployment_refusal(_DB([]), d, _change()))


# --- the manual Ansible flow: what runs is what was approved -------------------------

def _request(**kw):
    from api.schemas import DeploymentRequest
    return DeploymentRequest(environment="production", **kw)


def test_manual_run_comes_from_the_change():
    from api.deployments import reviewed_manual_run
    change = _change(deploy={"playbook": "site.yml", "extra_vars": {"v": 1}})
    run = reviewed_manual_run(change, _request())
    assert run["playbook"] == "site.yml" and run["inventory"] == "production.ini"


def test_manual_run_must_be_declared():
    from api.deployments import reviewed_manual_run
    with pytest.raises(ValueError, match="payload.deploy"):
        reviewed_manual_run(_change(), _request(playbook_name="site.yml"))


@pytest.mark.parametrize("override", [{"playbook_name": "other.yml"}, {"inventory": "all.ini"},
                                      {"extra_vars": {"v": 2}}, {"target_node_id": "n2"}])
def test_the_deployer_cannot_change_the_approved_run(override):
    from api.deployments import reviewed_manual_run
    change = _change(deploy={"playbook": "site.yml", "inventory": "production.ini", "extra_vars": {"v": 1},
                             "target_node_id": "n1"})
    with pytest.raises(ValueError, match="differs"):
        reviewed_manual_run(change, _request(**override))


@pytest.mark.parametrize("path", ["../../etc/x.yml", "/tmp/x.yml", "a/../../x.yml"])
def test_manual_run_paths_stay_inside_the_playbook_directory(path):
    from api.deployments import validate_manual_run
    with pytest.raises(ValueError):
        validate_manual_run({"playbook": path})


# --- startup refusal of published development values ---------------------------------

def test_published_dev_secrets_are_refused(monkeypatch):
    from core import startup_checks
    monkeypatch.setenv("LEDGER_HMAC_KEY", "local-development-ledger-key-do-not-use-in-production")
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    with pytest.raises(startup_checks.InsecureConfiguration, match="LEDGER_HMAC_KEY"):
        startup_checks.enforce()


def test_demo_passwords_are_refused(monkeypatch, signing):
    from core import security, startup_checks
    from core.crypto import hash_password
    monkeypatch.setenv("LEDGER_HMAC_KEY", "a-real-key")
    monkeypatch.setattr(security, "basic_users", {"admin": security.User("admin", hash_password("adminpass"), "admin")})
    assert any("demo password" in p for p in startup_checks.problems())


def test_every_committed_demo_user_is_refused_in_production(monkeypatch, signing):
    """Each login in the compose file has a published password: production refuses all."""
    from core import security, startup_checks
    for compose in ("docker-compose.yml",):
        line = re.search(r"BASIC_AUTH_USERS: (\S+)", open(compose).read()).group(1)
        users = security.parse_basic_users(line)
        assert {"admin", "editor", "reviewer", "approver", "viewer", "auditor"} <= set(users), compose
        assert users["auditor"].role == "auditor"
        monkeypatch.setenv("LEDGER_HMAC_KEY", "a-real-key")
        for name, user in users.items():
            monkeypatch.setattr(security, "basic_users", {name: user})
            assert any("demo password" in p for p in startup_checks.problems()), (compose, name)


@pytest.mark.parametrize("env", ["development", "test", "staging"])
def test_non_production_starts_with_warnings(monkeypatch, env):
    from core import startup_checks
    monkeypatch.delenv("LEDGER_HMAC_KEY", raising=False)
    monkeypatch.setenv("DIFFPLANE_ENV", env)
    startup_checks.enforce()  # does not raise


def test_unsigned_order_runs_only_outside_production(monkeypatch):
    from types import SimpleNamespace
    for name in ("GOVERNANCE_SIGNING_KEY", "ATTESTATION_SIGNING_KEY", "REQUIRE_GOVERNANCE_SIGNATURES"):
        monkeypatch.delenv(name, raising=False)
    order = SimpleNamespace(deployment_id="d", change_id="c", environment="staging", executor="ansible",
                            executor_config=None, playbook_name="p.yml", inventory=None, extra_vars=None,
                            datacenter=None, target_node_id=None, commit_sha=None, subject_hash=None,
                            triggered_by="alice", order_signature=None)
    monkeypatch.setenv("DIFFPLANE_ENV", "development")
    assert deploy_orders.order_is_authentic(order)
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    assert not deploy_orders.order_is_authentic(order)
