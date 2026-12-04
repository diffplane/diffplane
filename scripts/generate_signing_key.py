#!/usr/bin/env python3
"""Generate an Ed25519 key pair for signing SOC2 attestations.

    python scripts/generate_signing_key.py

Prints the private key for ATTESTATION_SIGNING_KEY and the matching public key.
Publish the public key: it is what lets an auditor verify an attestation without
access to Diffplane. Keep the private key outside the database's blast radius -- an
attacker who holds both the database and the signing key can forge a sign-off.
"""

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main() -> int:
    private = Ed25519PrivateKey.generate()
    private_raw = private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_raw = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    print("ATTESTATION_SIGNING_KEY=" + base64.b64encode(private_raw).decode())
    print()
    print("# Public key -- publish this so attestations can be verified independently:")
    print("# " + base64.b64encode(public_raw).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
