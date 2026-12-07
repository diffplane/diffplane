#!/usr/bin/env python3
"""Generate an Ed25519 key pair for signing attestations or governance records.

    python scripts/generate_signing_key.py                 # ATTESTATION_SIGNING_KEY
    python scripts/generate_signing_key.py --governance    # GOVERNANCE_SIGNING_KEY

Prints the private key and the matching public key. The governance key signs
approvals, deployment orders and audit checkpoints (core/signer.py); in production
prefer SIGNER_BACKEND=vault-transit, so the private key never leaves Vault.
Publish the public key: it is what lets an auditor verify an attestation without
access to Diffplane. Keep the private key outside the database's blast radius -- an
attacker who holds both the database and the signing key can forge a sign-off.
"""

import base64
import sys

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
    name = "GOVERNANCE_SIGNING_KEY" if "--governance" in sys.argv else "ATTESTATION_SIGNING_KEY"
    print(f"{name}=" + base64.b64encode(private_raw).decode())
    print()
    print("# Public key -- publish this so signatures can be verified independently:")
    print("# " + base64.b64encode(public_raw).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
