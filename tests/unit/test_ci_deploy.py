"""GitLab CI deployments: only a GitLab-signed ID token for the job's own project,
commit and protected ref may ask for one, and a repository deployed per datacenter
runs where the datacenter says."""

import asyncio
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from jwt.algorithms import RSAAlgorithm

from api import ci_deploy
from services.deploy_config import for_datacenter, validate

ISSUER = "https://gitlab.example.test"


def _keypair(kid):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(RSAAlgorithm.to_jwk(private.public_key()))
    public.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private, public


@pytest.fixture
def gitlab(monkeypatch):
    private, public = _keypair("gitlab-key")
    monkeypatch.setenv("GITLAB_CI_ISSUER", ISSUER)
    monkeypatch.setenv("GITLAB_CI_AUDIENCE", "https://diffplane.example.test")
    monkeypatch.delenv("GITLAB_CI_REQUIRE_PROTECTED_REF", raising=False)
    monkeypatch.setattr(ci_deploy, "_jwks_keys", lambda force=False: [public])
    return private


def _token(private, kid="gitlab-key", **overrides):
    now = int(time.time())
    claims = {
        "iss": ISSUER, "aud": "https://diffplane.example.test", "iat": now, "exp": now + 600,
        "sub": "project_path:acme/payments-infra:ref_type:branch:ref:main",
        "project_id": "4101", "project_path": "acme/payments-infra", "ref": "main", "ref_protected": "true",
        "sha": "66e8351a9c0b4d1e2f3a4b5c6d7e8f9012345678", "pipeline_id": "900", "job_id": "12345",
        "user_login": "maria",
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, private, algorithm="RS256", headers={"kid": kid})


def test_valid_id_token_is_accepted(gitlab):
    claims = ci_deploy.verify_id_token(_token(gitlab))
    assert claims["project_path"] == "acme/payments-infra" and claims["job_id"] == "12345"


@pytest.mark.parametrize("overrides", [
    {"aud": "someone-else"},
    {"iss": "https://evil.example.test"},
    {"exp": int(time.time()) - 3600},
    {"sha": None},
    {"project_path": None},
])
def test_bad_id_tokens_are_rejected(gitlab, overrides):
    with pytest.raises(HTTPException) as e:
        ci_deploy.verify_id_token(_token(gitlab, **overrides))
    assert e.value.status_code == 401


def test_token_signed_by_another_key_is_rejected(gitlab):
    other, _ = _keypair("gitlab-key")
    with pytest.raises(HTTPException):
        ci_deploy.verify_id_token(_token(other))


def test_unconfigured_issuer_refuses(monkeypatch):
    monkeypatch.delenv("GITLAB_CI_ISSUER", raising=False)
    with pytest.raises(HTTPException) as e:
        ci_deploy.verify_id_token("x.y.z")
    assert e.value.status_code in (401, 503)


@pytest.mark.parametrize("repository", [
    "https://gitlab.example.test/acme/payments-infra",
    "https://gitlab.example.test/acme/payments-infra.git/",
    "git@gitlab.example.test:acme/payments-infra.git",
    "acme/Payments-Infra",
])
def test_repository_forms_match_the_project(repository):
    assert ci_deploy.repo_path(repository) == "acme/payments-infra"


class _Audit:
    def __init__(self):
        self.denials = []

    def log_denial(self, **kw):
        self.denials.append(kw)


def _request(**overrides):
    body = {"repository": "https://gitlab.example.test/acme/payments-infra", "commit": "66e8351a",
            "environment": "production", "datacenter": "dc1"}
    body.update(overrides)
    return ci_deploy.CIDeployRequest(**body)


@pytest.mark.parametrize("body, claims, words", [
    ({"repository": "acme/other-repo"}, {}, "not acme/other-repo"),
    ({"commit": "deadbeef"}, {}, "not deadbeef"),
    ({}, {"ref_protected": "false", "ref": "feature/x"}, "not a protected"),
])
def test_request_must_agree_with_the_token(gitlab, body, claims, words):
    token_claims = ci_deploy.verify_id_token(_token(gitlab, **claims))
    audit = _Audit()
    with pytest.raises(HTTPException) as e:
        # Refused before the database is consulted.
        asyncio.run(ci_deploy.request_deployment(_request(**body), token_claims, db=None, audit=audit))
    assert e.value.status_code == 403 and words in e.value.detail
    assert audit.denials and audit.denials[0]["details"]["origin"]["job_id"] == "12345"


def test_commit_must_look_like_a_sha():
    with pytest.raises(ValueError):
        _request(commit="main; rm -rf /")


# --- datacenters in deploy settings -------------------------------------------

ANSIBLE = {"playbook": "site.yml", "inventory": "inventories/production.ini", "extra_vars": {"app": "payments"},
           "datacenters": {"dc1": {"target_node_id": "receptor-dc1", "inventory": "inventories/dc1.ini"},
                           "dc2": {"target_node_id": "receptor-dc2", "extra_vars": {"region": "fra"}}}}


def _resolved(executor, settings):
    return {"executor": executor, "settings": validate(executor, settings), "from": ["*"]}


def test_datacenter_override_chooses_node_and_merges_vars():
    dc2 = for_datacenter(_resolved("ansible", ANSIBLE), "DC2")
    assert dc2["datacenter"] == "dc2"
    assert dc2["settings"]["target_node_id"] == "receptor-dc2"
    assert dc2["settings"]["extra_vars"] == {"app": "payments", "region": "fra"}
    assert "datacenters" not in dc2["settings"]
    dc1 = for_datacenter(_resolved("ansible", ANSIBLE), "dc1")
    assert dc1["settings"]["inventory"] == "inventories/dc1.ini"


def test_repository_with_datacenters_needs_one_of_them():
    with pytest.raises(ValueError, match="name the datacenter"):
        for_datacenter(_resolved("ansible", ANSIBLE), None)
    with pytest.raises(ValueError, match="not configured"):
        for_datacenter(_resolved("ansible", ANSIBLE), "dc3")


def test_repository_without_datacenters_takes_none():
    plain = _resolved("terraform", {"working_dir": "infra"})
    assert for_datacenter(plain, None)["datacenter"] is None
    with pytest.raises(ValueError):
        for_datacenter(plain, "dc1")


@pytest.mark.parametrize("override", [
    {"playbook": "other.yml"},                 # what runs is not chosen per datacenter
    {"inventory": "../../etc/hosts"},           # still inside the repository
])
def test_datacenter_cannot_change_what_runs(override):
    settings = {"playbook": "site.yml", "datacenters": {"dc1": override}}
    with pytest.raises(ValueError):
        for_datacenter(_resolved("ansible", settings), "dc1")


def test_bad_datacenter_names_are_refused():
    with pytest.raises(ValueError):
        validate("terraform", {"datacenters": {"DC 1": {"executor_id": "x"}}})
    with pytest.raises(ValueError):
        validate("terraform", {"datacenters": {"dc1": {"command": "destroy"}}})


def test_unknown_key_ids_refetch_the_key_set_at_most_every_30s(monkeypatch):
    """GitLab rotating its key is picked up at once; a flood of made-up key ids is not
    a flood of requests to GitLab."""
    monkeypatch.setenv("GITLAB_CI_ISSUER", ISSUER)
    monkeypatch.setattr(ci_deploy, "_jwks", {"keys": None, "fetched": 0.0, "url": None})
    fetches = []

    class _Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"keys": [{"kid": "k1"}]}

    monkeypatch.setattr(ci_deploy.requests, "get", lambda url, **kw: fetches.append(url) or _Reply())
    ci_deploy._jwks_keys()
    ci_deploy._jwks_keys(force=True)
    ci_deploy._jwks_keys(force=True)
    assert len(fetches) == 1
    ci_deploy._jwks["fetched"] -= ci_deploy.JWKS_MIN_REFRESH_SECONDS + 1
    ci_deploy._jwks_keys(force=True)
    assert len(fetches) == 2 and fetches[0] == f"{ISSUER}/oauth/discovery/keys"
