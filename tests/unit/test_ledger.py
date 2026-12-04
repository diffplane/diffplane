"""Tests for hash chaining and attestation signing.

The properties worth pinning are the negative ones: that a modified record, a deleted
record and a reordered record are each detected, and that a signature cannot be
reproduced without the private key. An implementation that only ever gets tested on
untampered data proves nothing.
"""

import base64

import pytest

from core import ledger


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("LEDGER_HMAC_KEY", "test-chain-key")
    yield


def build_chain(payloads):
    """Return [(id, prev_hash, record_hash, payload)] for a well-formed chain."""
    out, prev = [], None
    for i, payload in enumerate(payloads, 1):
        h = ledger.chain_hash(prev, payload)
        out.append((i, prev, h, payload))
        prev = h
    return out


class TestChain:
    def test_intact_chain_verifies(self):
        chain = build_chain([{"a": 1}, {"a": 2}, {"a": 3}])
        result = ledger.verify_chain(chain)
        assert result["valid"] and result["checked"] == 3

    def test_modified_record_is_detected(self):
        chain = build_chain([{"a": 1}, {"a": 2}, {"a": 3}])
        i, prev, h, _ = chain[1]
        chain[1] = (i, prev, h, {"a": "tampered"})
        result = ledger.verify_chain(chain)
        assert not result["valid"]
        assert result["broken_at"] == 2
        assert "modified" in result["reason"]

    def test_deleted_record_is_detected(self):
        chain = build_chain([{"a": 1}, {"a": 2}, {"a": 3}])
        del chain[1]
        result = ledger.verify_chain(chain)
        assert not result["valid"]
        assert "discontinuous" in result["reason"]

    def test_reordered_records_are_detected(self):
        chain = build_chain([{"a": 1}, {"a": 2}, {"a": 3}])
        chain[1], chain[2] = chain[2], chain[1]
        assert not ledger.verify_chain(chain)["valid"]

    def test_appending_a_forged_record_is_detected(self):
        """An attacker who cannot recompute the chain cannot append convincingly."""
        chain = build_chain([{"a": 1}, {"a": 2}])
        chain.append((3, chain[-1][2], "0" * 64, {"a": "forged"}))
        assert not ledger.verify_chain(chain)["valid"]

    def test_rewriting_the_chain_requires_the_key(self, monkeypatch):
        """With the key, an attacker could recompute the tail; without it, not.

        This is why the chain hash is an HMAC rather than a plain digest."""
        chain = build_chain([{"a": 1}, {"a": 2}, {"a": 3}])
        monkeypatch.setenv("LEDGER_HMAC_KEY", "attackers-guess")
        rebuilt = build_chain([{"a": 1}, {"a": "tampered"}, {"a": 3}])
        monkeypatch.setenv("LEDGER_HMAC_KEY", "test-chain-key")
        assert not ledger.verify_chain(rebuilt)["valid"]

    def test_empty_chain_is_valid(self):
        assert ledger.verify_chain([])["valid"]

    def test_canonical_form_is_order_independent(self):
        assert ledger.canonical({"b": 1, "a": 2}) == ledger.canonical({"a": 2, "b": 1})


class TestSigning:
    @pytest.fixture
    def signing_key(self, monkeypatch):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        raw = key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        monkeypatch.setenv("ATTESTATION_SIGNING_KEY", base64.b64encode(raw).decode())
        return key

    def test_signature_verifies_with_public_key_alone(self, signing_key):
        payload = {"control_code": "CC6.1", "signed_by": "alice"}
        sig, pub = ledger.sign(payload)
        assert sig and pub
        assert ledger.verify_signature(payload, sig, pub)

    def test_modified_payload_fails_verification(self, signing_key):
        payload = {"control_code": "CC6.1", "signed_by": "alice"}
        sig, pub = ledger.sign(payload)
        assert not ledger.verify_signature({"control_code": "CC6.1", "signed_by": "mallory"}, sig, pub)

    def test_signature_from_another_key_fails(self, signing_key, monkeypatch):
        payload = {"x": 1}
        _, pub = ledger.sign(payload)

        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        other = Ed25519PrivateKey.generate()
        raw = other.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        monkeypatch.setenv("ATTESTATION_SIGNING_KEY", base64.b64encode(raw).decode())
        forged, _ = ledger.sign(payload)
        assert not ledger.verify_signature(payload, forged, pub)

    def test_unsigned_when_no_key_configured(self, monkeypatch):
        monkeypatch.delenv("ATTESTATION_SIGNING_KEY", raising=False)
        assert ledger.sign({"x": 1}) == (None, None)
        assert not ledger.signing_enabled()

    def test_garbage_signature_is_rejected_not_crashed(self, signing_key):
        _, pub = ledger.sign({"x": 1})
        assert not ledger.verify_signature({"x": 1}, "not-base64!!", pub)
        assert not ledger.verify_signature({"x": 1}, "", pub)
        assert not ledger.verify_signature({"x": 1}, "abc", "")
