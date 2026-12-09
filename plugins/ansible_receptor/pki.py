"""Certificates for Diffplane's Receptor execution nodes.

Diffplane issues node certificates the way AWX did: from the mesh CA it has mounted
(never stored in the database), one fresh key and certificate per request, handed out as
an "install bundle" and not kept. The CA key and the work-signing public key come from
files: a Kubernetes Secret, or a secret store mounted with the Secrets Store CSI driver
(helm: receptor.secrets). Only the app pod that issues bundles mounts them.

    RECEPTOR_CA_DIR/ca.crt           mesh CA certificate
    RECEPTOR_CA_DIR/ca.key           mesh CA private key
    RECEPTOR_CA_DIR/work-public.pem  public half of the controller's work-signing key

Receptor checks a node's identity against a SAN otherName (OID 1.3.6.1.4.1.2312.19.1,
UTF8String), so the certificates carry it the way receptor's MakeReceptorSAN writes it.
"""

import datetime
import hashlib
import ipaddress
import os
from dataclasses import dataclass
from typing import List, Optional, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

RECEPTOR_NAME_OID = x509.ObjectIdentifier("1.3.6.1.4.1.2312.19.1")
DEFAULT_CA_DIR = "/etc/diffplane/receptor-ca"


class PKINotConfigured(RuntimeError):
    """The mesh CA is not mounted; node certificates cannot be issued."""


def ca_dir() -> str:
    return os.getenv("RECEPTOR_CA_DIR", DEFAULT_CA_DIR)


def node_cert_days() -> int:
    return int(os.getenv("RECEPTOR_NODE_CERT_DAYS", "730"))


@dataclass
class MeshCA:
    cert: x509.Certificate
    key: object
    cert_pem: str
    work_public_pem: str

    @property
    def fingerprint(self) -> str:
        return _fingerprint(self.cert)


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        raise PKINotConfigured(f"{path} is missing (RECEPTOR_CA_DIR={ca_dir()})")


def load_ca(directory: Optional[str] = None, with_key: bool = True) -> MeshCA:
    directory = directory or ca_dir()
    cert_pem = _read(os.path.join(directory, "ca.crt"))
    work_public = _read(os.path.join(directory, "work-public.pem"))
    cert = x509.load_pem_x509_certificate(cert_pem)
    key = None
    if with_key:
        key = serialization.load_pem_private_key(_read(os.path.join(directory, "ca.key")), password=None)
        if key.public_key().public_numbers() != cert.public_key().public_numbers():
            raise PKINotConfigured("ca.key does not belong to ca.crt")
    # Fail now, not on a node, if the public key is unusable.
    serialization.load_pem_public_key(work_public)
    return MeshCA(cert=cert, key=key, cert_pem=cert_pem.decode(), work_public_pem=work_public.decode())


def _der_utf8string(value: str) -> bytes:
    raw = value.encode("utf-8")
    n = len(raw)
    if n < 0x80:
        length = bytes([n])
    else:
        size = (n.bit_length() + 7) // 8
        length = bytes([0x80 | size]) + n.to_bytes(size, "big")
    return b"\x0c" + length + raw


def _fingerprint(cert: x509.Certificate) -> str:
    return cert.fingerprint(hashes.SHA256()).hex(":").upper()


def _host_of(address: str) -> str:
    """'host:port', '[v6]:port' or a bare host -> host."""
    address = address.strip()
    if address.startswith("["):
        return address[1:address.index("]")]
    if address.count(":") == 1:
        return address.split(":", 1)[0]
    return address


def subject_names(node_id: str, address: str) -> Tuple[List[str], List[str]]:
    """DNS names and IP addresses a node certificate carries: the node ID, and the
    host part of the address the controller dials (TLS checks the certificate
    against that host)."""
    dns, ips = [], []
    for name in (node_id, _host_of(address or "")):
        if not name:
            continue
        try:
            ip = str(ipaddress.ip_address(name))
            if ip not in ips:
                ips.append(ip)
        except ValueError:
            if name not in dns:
                dns.append(name)
    return dns, ips


def _authority_key_identifier(ca_cert: x509.Certificate) -> x509.AuthorityKeyIdentifier:
    """The CA's own Subject Key Identifier, copied. Computing it from the CA's public key
    gives a different value than receptor's CA carries (Go derives it differently), and
    OpenSSL then cannot find the issuer: `openssl verify` fails although Go's TLS, which
    matches issuers by name, accepts the chain."""
    try:
        ski = ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
        return x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski)
    except x509.ExtensionNotFound:
        return x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key())


@dataclass
class IssuedCertificate:
    cert_pem: str
    key_pem: str
    serial: str
    not_after: datetime.datetime
    fingerprint: str


def issue_node_certificate(ca: MeshCA, node_id: str, dns_names: List[str], ip_addresses: List[str],
                           days: Optional[int] = None) -> IssuedCertificate:
    if ca.key is None:
        raise PKINotConfigured("CA key not loaded")
    days = days or node_cert_days()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    not_after = min(now + datetime.timedelta(days=days), ca.cert.not_valid_after_utc)

    sans: List[x509.GeneralName] = [x509.DNSName(n) for n in dns_names]
    sans += [x509.IPAddress(ipaddress.ip_address(i)) for i in ip_addresses]
    sans.append(x509.OtherName(RECEPTOR_NAME_OID, _der_utf8string(node_id)))

    cert = (
        x509.CertificateBuilder()
        # X.509 caps the CN at 64 characters; receptor identifies the node by the
        # otherName below, which carries the full ID.
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id[:64])]))
        .issuer_name(ca.cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True, content_commitment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                     crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]),
                       critical=False)
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(_authority_key_identifier(ca.cert), critical=False)
        .sign(ca.key, hashes.SHA256())
    )
    return IssuedCertificate(
        cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode(),
        key_pem=key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                  serialization.NoEncryption()).decode(),
        serial=format(cert.serial_number, "x"),
        not_after=not_after,
        fingerprint=_fingerprint(cert),
    )


def receptor_names(cert: x509.Certificate) -> List[str]:
    """Node IDs a certificate is valid for, as receptor reads them."""
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    names = []
    for other in san.get_values_for_type(x509.OtherName):
        if other.type_id == RECEPTOR_NAME_OID and other.value[:1] == b"\x0c":
            # strip tag and length
            length = other.value[1]
            offset = 2 if length < 0x80 else 2 + (length & 0x7F)
            names.append(other.value[offset:].decode("utf-8"))
    return names
