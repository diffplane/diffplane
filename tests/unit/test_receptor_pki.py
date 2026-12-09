"""Node certificates Diffplane issues for its Receptor execution nodes."""

import datetime

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from plugins.ansible_receptor import pki


def _write_ca(directory, days=3650, key=None, ski=None):
    key = key or rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test Receptor CA")])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    )
    if ski:
        cert = cert.add_extension(x509.SubjectKeyIdentifier(ski), critical=False)
    cert = (
        cert.sign(key, hashes.SHA256())
    )
    work = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (directory / "ca.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / "ca.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                         serialization.PrivateFormat.TraditionalOpenSSL,
                                                         serialization.NoEncryption()))
    (directory / "work-public.pem").write_bytes(work.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return cert


@pytest.fixture
def ca(tmp_path):
    _write_ca(tmp_path)
    return pki.load_ca(str(tmp_path))


def test_issued_certificate_is_signed_by_the_ca_and_names_the_node(ca):
    node = "exec-01.dc1.example.com"
    issued = pki.issue_node_certificate(ca, node, [node], [], days=30)
    cert = x509.load_pem_x509_certificate(issued.cert_pem.encode())

    cert.verify_directly_issued_by(ca.cert)
    assert pki.receptor_names(cert) == [node]
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == [node]
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert {ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH} <= set(eku)
    assert not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    key = serialization.load_pem_private_key(issued.key_pem.encode(), password=None)
    assert key.public_key().public_numbers() == cert.public_key().public_numbers()
    assert issued.fingerprint == ca_fp(cert)


def ca_fp(cert):
    return cert.fingerprint(hashes.SHA256()).hex(":").upper()


def test_every_bundle_has_a_new_key(ca):
    a = pki.issue_node_certificate(ca, "n1", ["n1"], [], days=30)
    b = pki.issue_node_certificate(ca, "n1", ["n1"], [], days=30)
    assert a.key_pem != b.key_pem and a.serial != b.serial


def test_validity_never_exceeds_the_ca(tmp_path):
    _write_ca(tmp_path, days=10)
    ca = pki.load_ca(str(tmp_path))
    issued = pki.issue_node_certificate(ca, "n1", ["n1"], [], days=730)
    assert issued.not_after <= ca.cert.not_valid_after_utc


def test_long_node_id_uses_long_form_length(ca):
    node = "x" * 200 + ".example"
    cert = x509.load_pem_x509_certificate(pki.issue_node_certificate(ca, node, [], [], days=1).cert_pem.encode())
    assert pki.receptor_names(cert) == [node]


@pytest.mark.parametrize("address,dns,ips", [
    ("exec-01.dc1.example.com:27199", ["exec-01.dc1.example.com"], []),
    ("10.1.2.3:27199", ["node-a"], ["10.1.2.3"]),
    ("[fd00::1]:27199", ["node-a"], ["fd00::1"]),
    ("other-name.example", ["node-a", "other-name.example"], []),
    ("", ["node-a"], []),
])
def test_subject_names(address, dns, ips):
    node = "exec-01.dc1.example.com" if "exec-01" in address else "node-a"
    got_dns, got_ips = pki.subject_names(node, address)
    assert got_dns == ([node] if "exec-01" in address else dns)
    assert got_ips == ips


def test_missing_ca_is_reported(tmp_path):
    with pytest.raises(pki.PKINotConfigured):
        pki.load_ca(str(tmp_path))


def test_mismatched_ca_key_is_refused(tmp_path):
    _write_ca(tmp_path)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "ca.key").write_bytes(other.private_bytes(serialization.Encoding.PEM,
                                                          serialization.PrivateFormat.TraditionalOpenSSL,
                                                          serialization.NoEncryption()))
    with pytest.raises(pki.PKINotConfigured):
        pki.load_ca(str(tmp_path))


def test_public_material_loads_without_the_key(tmp_path):
    _write_ca(tmp_path)
    (tmp_path / "ca.key").unlink()
    ca = pki.load_ca(str(tmp_path), with_key=False)
    assert ca.key is None and "BEGIN PUBLIC KEY" in ca.work_public_pem
    with pytest.raises(pki.PKINotConfigured):
        pki.issue_node_certificate(ca, "n1", ["n1"], [])


def test_authority_key_id_is_the_cas_own(tmp_path):
    """Receptor's CA carries a key ID that is not SHA-1 of its public key. The issued
    certificate must copy it, or OpenSSL cannot build the chain (openssl verify fails)."""
    ski = bytes(range(20))
    _write_ca(tmp_path, ski=ski)
    ca = pki.load_ca(str(tmp_path))
    cert = x509.load_pem_x509_certificate(pki.issue_node_certificate(ca, "n1", ["n1"], [], days=1).cert_pem.encode())
    aki = cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
    assert aki.key_identifier == ski


def test_openssl_accepts_the_chain(tmp_path):
    import shutil, subprocess
    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")
    _write_ca(tmp_path, ski=bytes(range(20)))
    ca = pki.load_ca(str(tmp_path))
    (tmp_path / "node.crt").write_text(pki.issue_node_certificate(ca, "n1", ["n1"], [], days=1).cert_pem)
    res = subprocess.run(["openssl", "verify", "-CAfile", str(tmp_path / "ca.crt"), str(tmp_path / "node.crt")],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
