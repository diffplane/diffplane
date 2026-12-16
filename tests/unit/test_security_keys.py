"""Hardware security keys and signed release notes, with a software authenticator
that answers exactly as a FIDO2 key (e.g. a YubiKey) does through the browser."""

import hashlib
import json
import os
import struct
from types import SimpleNamespace

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Change, ReleaseNotesDocument, ReleaseNotesSignature, SecurityKey, WebAuthnChallenge
from core.settings import settings
from services import release_notes, release_notes_pdf, security_keys
from services.security_keys import SecurityKeyError, b64url, unb64url

ORIGIN = "http://localhost:8080"


class SoftKey:
    """A FIDO2 authenticator in software: P-256, packed-less ("none") attestation."""

    def __init__(self, rp_id="localhost", user_verified=True):
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(16)
        self.rp_hash = hashlib.sha256(rp_id.encode()).digest()
        self.count = 0
        self.flags = 0x01 | (0x04 if user_verified else 0)   # user present (+ verified)

    def _client(self, kind, challenge_b64, origin):
        return json.dumps({"type": kind, "challenge": challenge_b64, "origin": origin}).encode()

    def create(self, options, origin=ORIGIN):
        nums = self.private.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
        auth = (self.rp_hash + bytes([self.flags | 0x40]) + struct.pack(">I", self.count) + bytes(16)
                + struct.pack(">H", len(self.credential_id)) + self.credential_id + cose)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        cid = b64url(self.credential_id)
        return {"id": cid, "rawId": cid, "type": "public-key",
                "response": {"clientDataJSON": b64url(self._client("webauthn.create", options["challenge"], origin)),
                             "attestationObject": b64url(att), "transports": ["usb"]}}

    def get(self, options, origin=ORIGIN):
        self.count += 1
        auth = self.rp_hash + bytes([self.flags]) + struct.pack(">I", self.count)
        client = self._client("webauthn.get", options["challenge"], origin)
        sig = self.private.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        cid = b64url(self.credential_id)
        return {"id": cid, "rawId": cid, "type": "public-key",
                "response": {"clientDataJSON": b64url(client), "authenticatorData": b64url(auth),
                             "signature": b64url(sig)}}


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for model in (Change, SecurityKey, WebAuthnChallenge, ReleaseNotesDocument, ReleaseNotesSignature):
        model.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture(autouse=True)
def site(monkeypatch):
    monkeypatch.setattr(settings, "webauthn_rp_id", "localhost")
    monkeypatch.setattr(settings, "webauthn_origins", ORIGIN)


def enrol(db, username, key=None):
    key = key or SoftKey()
    opts = security_keys.registration_options(db, username)
    security_keys.register(db, username, opts["request_id"], key.create(opts["options"]), f"{username}'s key")
    return key


def test_register_and_test_a_key(db):
    key = enrol(db, "alice")
    opts = security_keys.authentication_options(db, "alice", "test")
    found, _, details = security_keys.authenticate(db, "alice", "test", opts["request_id"], key.get(opts["options"]))
    assert found.username == "alice" and details["user_verified"] and found.sign_count == 1


def test_a_challenge_is_used_once(db):
    key = enrol(db, "alice")
    opts = security_keys.authentication_options(db, "alice", "test")
    answer = key.get(opts["options"])
    security_keys.authenticate(db, "alice", "test", opts["request_id"], answer)
    with pytest.raises(SecurityKeyError):
        security_keys.authenticate(db, "alice", "test", opts["request_id"], answer)


def test_another_site_or_user_is_refused(db):
    key = enrol(db, "alice")
    opts = security_keys.authentication_options(db, "alice", "test")
    with pytest.raises(SecurityKeyError):    # phishing site: the browser reports its real origin
        security_keys.authenticate(db, "alice", "test", opts["request_id"], key.get(opts["options"], "https://evil.example"))
    enrol(db, "bob")
    opts = security_keys.authentication_options(db, "bob", "test")
    with pytest.raises(SecurityKeyError):    # alice's key answering bob's request
        security_keys.authenticate(db, "bob", "test", opts["request_id"], key.get(opts["options"]))


def test_no_key_no_options(db):
    with pytest.raises(SecurityKeyError):
        security_keys.authentication_options(db, "nobody", "test")


def make_doc(db, content="# Notes\n- **Change**: x"):
    doc = ReleaseNotesDocument(id="doc1", change_id="chg-1", template="sox_release_notes", content=content,
                               sha256=hashlib.sha256(content.encode()).hexdigest(), created_by="alice")
    db.add(doc)
    db.commit()
    return doc


def sign_as(db, doc, change, user, key, role):
    opts = release_notes.signing_options(db, doc, change, user, role)
    return release_notes.sign(db, doc, change, user, opts["request_id"], key.get(opts["options"]))


def test_signing_release_notes_and_checking_them_again(db):
    doc = make_doc(db)
    change = SimpleNamespace(author="dev", payload={})
    dev, qa, admin = (enrol(db, n) for n in ("dev", "qa", "boss"))
    sign_as(db, doc, change, {"username": "dev", "role": "editor"}, dev, "developer")
    sign_as(db, doc, change, {"username": "qa", "role": "editor"}, qa, "qa")
    sign_as(db, doc, change, {"username": "boss", "role": "admin"}, admin, "compliance")
    sigs = release_notes.signatures(db, doc)
    assert [s.role for s in sigs] == ["developer", "qa", "compliance"]
    assert all(security_keys.verify_stored_signature(doc.sha256, s)["valid"] for s in sigs)
    # The signature is bound to the document's hash: another text does not verify.
    other = hashlib.sha256(b"# Notes\n- **Change**: y").hexdigest()
    assert not security_keys.verify_stored_signature(other, sigs[0])["valid"]
    ev = release_notes.evidence(doc, sigs)
    assert ev["document"]["sha256"] == doc.sha256 and len(ev["signatures"]) == 3


def test_who_may_sign(db):
    doc = make_doc(db)
    change = SimpleNamespace(author="dev", payload={})
    viewer = {"username": "v", "role": "viewer"}
    assert "editor" in release_notes.may_sign(db, doc, change, viewer, "developer")
    assert "admin" in release_notes.may_sign(db, doc, change, {"username": "e", "role": "editor"}, "compliance")
    # The author may sign as developer, not as verifier or compliance officer.
    author = {"username": "dev", "role": "admin"}
    assert release_notes.may_sign(db, doc, change, author, "developer") is None
    assert "author" in release_notes.may_sign(db, doc, change, author, "qa")
    # One person, one role.
    key = enrol(db, "dev")
    sign_as(db, doc, change, author, key, "developer")
    assert "already signed" in release_notes.may_sign(db, doc, change, {"username": "x", "role": "editor"}, "developer")
    assert "already signed" in release_notes.may_sign(db, doc, change, author, "compliance")


def test_optional_roles(db):
    doc = make_doc(db)
    change = SimpleNamespace(author="dev", payload={})
    editor = {"username": "ops", "role": "editor"}
    assert release_notes.may_sign(db, doc, change, editor, "devops") is None
    assert "admin" in release_notes.may_sign(db, doc, change, editor, "ciso")
    assert "author" in release_notes.may_sign(db, doc, change, {"username": "dev", "role": "admin"}, "ciso")
    assert [r["role"] for r in release_notes.REQUIRED_ROLES] == ["developer", "qa", "compliance"]
    # Optional roles only get a sign-off row once someone signed them.
    assert [r["role"] for r in release_notes.shown_roles(set())] == ["developer", "qa", "compliance"]
    assert [r["role"] for r in release_notes.shown_roles({"ciso"})] == ["developer", "qa", "ciso", "compliance"]


def test_archive_lists_signed_documents(db):
    from api.release_notes import archive
    db.add(Change(id="chg-1", repository="infra", environment="production", status="approved", payload="{}"))
    doc = make_doc(db)
    db.add(ReleaseNotesDocument(id="doc2", change_id="chg-1", template="sox_release_notes", content="draft",
                                sha256=hashlib.sha256(b"draft").hexdigest(), created_by="alice"))
    db.commit()
    viewer = {"username": "v", "role": "viewer"}
    assert archive(include_unsigned=False, limit=10, db=db, user=viewer) == []
    change = SimpleNamespace(author="dev", payload={})
    sign_as(db, doc, change, {"username": "dev", "role": "editor"}, enrol(db, "dev"), "developer")
    [row] = archive(include_unsigned=False, limit=10, db=db, user=viewer)
    assert row["id"] == "doc1" and row["environment"] == "production" and row["repository"] == "infra"
    assert row["signatures"][0]["username"] == "dev" and row["signatures"][0]["valid"] and row["all_valid"]
    assert row["required_signed"] == 1 and row["required"] == 3 and not row["complete"]
    assert {r["id"] for r in archive(include_unsigned=True, limit=10, db=db, user=viewer)} == {"doc1", "doc2"}


def test_pdf_renders_with_signatures(db):
    doc = make_doc(db, "# SOX → notes\n## 1. Info\n- **Risk**: 40 — ✅ PASS\nplain <b>text</b> & more")
    change = SimpleNamespace(author="dev", payload={})
    key = enrol(db, "dev")
    sign_as(db, doc, change, {"username": "dev", "role": "editor"}, key, "developer")
    sigs = release_notes.signatures(db, doc)
    data = release_notes_pdf.render(
        {"id": doc.id, "change_id": doc.change_id, "sha256": doc.sha256, "content": doc.content,
         "created_at": doc.created_at.isoformat(), "created_by": doc.created_by},
        [release_notes.signature_info(doc, s) for s in sigs], release_notes.SIGN_ROLES,
        release_notes.evidence(doc, sigs)["signatures"])
    assert data.startswith(b"%PDF") and len(data) > 2000


def test_signing_challenge_is_bound_to_document_role_and_nonce():
    a = security_keys.signing_challenge("ab" * 32, "qa", "n1")
    assert a != security_keys.signing_challenge("ab" * 32, "compliance", "n1")
    assert a != security_keys.signing_challenge("cd" * 32, "qa", "n1")
    assert a != security_keys.signing_challenge("ab" * 32, "qa", "n2")
    assert unb64url(b64url(a)) == a
