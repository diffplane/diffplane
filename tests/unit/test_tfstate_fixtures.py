"""Every state in tests/fixtures/tfstate is masked for auditors as its .expect.json says.

The same files are pushed through the real state backend by the integration smoke test
(scripts/smoke_test.py) on every build.
"""

import copy
import json
from pathlib import Path

import pytest

from plugins.tfstate_backend import statemodel as sm

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "tfstate"
CASES = sorted(FIXTURES.glob("*.tfstate"))


def load(path):
    return json.loads(path.read_text()), json.loads(path.with_suffix(".expect.json").read_text())


def test_there_are_fixtures():
    assert CASES and all(p.with_suffix(".expect.json").exists() for p in CASES)


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_fixture_is_masked_for_auditors(path):
    state, expect = load(path)
    original = copy.deepcopy(state)
    masked, count = sm.mask_state(state)
    text = json.dumps(masked)

    assert state == original                       # the stored version is never modified
    for secret in expect["secrets"]:
        assert secret in json.dumps(original), f"fixture lost its secret {secret}"
        assert secret not in text, secret
    assert expect["secret_marker"] not in text
    for value in expect["kept"]:
        assert value in text, f"over-masked: {value}"
    assert count >= expect["min_masked"]
    # Still a state file of the same shape.
    for key in ("version", "serial", "lineage", "terraform_version"):
        assert masked[key] == original[key]
    assert [(r["type"], r["name"], len(r["instances"])) for r in masked["resources"]] == \
           [(r["type"], r["name"], len(r["instances"])) for r in original["resources"]]
    assert set(masked.get("outputs", {})) == set(original.get("outputs", {}))


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_fixture_attributes_view_is_masked_for_auditors(path):
    state, expect = load(path)
    for resource in state["resources"]:
        for inst in resource["instances"]:
            attrs, _ = sm.mask_attributes(inst.get("attributes"), inst.get("sensitive_attributes"))
            assert expect["secret_marker"] not in json.dumps(attrs)


def test_blocks_that_describe_a_secret_stay_readable():
    state, _ = load(FIXTURES / "aws_with_secrets.tfstate")
    masked, _ = sm.mask_state(state)
    db = masked["resources"][0]["instances"][0]["attributes"]
    assert db["password"] == sm.AUDIT_MASK
    assert db["master_user_secret"][0]["secret_arn"].startswith("arn:aws:secretsmanager:")
    assert db["master_user_secret"][0]["secret_status"] == "active"


def test_a_list_of_plain_secrets_is_masked():
    masked, count = sm.mask_named_secrets({"client_secrets": ["a", "b"], "tokens": [{"name": "x", "token": "t"}]})
    assert masked == {"client_secrets": sm.AUDIT_MASK, "tokens": [{"name": "x", "token": sm.AUDIT_MASK}]}
    assert count == 2
