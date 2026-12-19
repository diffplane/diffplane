#!/usr/bin/env python3
"""Verify a Diffplane deployment record without Diffplane.

An auditor needs only this file, Python 3 and the `cryptography` package -- no
access to Diffplane or its database. Inputs come from the record's PDF or its
download (GET /api/deployments/{id}/record.json, whose response headers carry the
hashes and signature):

    python verify_deployment_record.py record.json \\
        --signature <X-Signature> --prev-hash <X-Prev-Hash> \\
        --public-key <a public key Diffplane publishes> [--body-sha256 <from the PDF>]

What it checks:
  1. the body's SHA-256 (and that it matches --body-sha256 when given);
  2. that the Ed25519 signature over
        {"kind":"deployment_record","payload":{"body_sha256":...,"prev_hash":...}}
     (canonical JSON: sorted keys, no spaces) verifies with the public key.
The signature covers the previous record's hash, so a valid record cannot have been
moved to another place in the ledger. Exit status 0: valid; 1: not.
"""

import argparse
import base64
import hashlib
import json
import sys

GENESIS = "0" * 64


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("body", help="the record body (record.json), exactly as downloaded")
    ap.add_argument("--signature", required=True, help="the record's Ed25519 signature (base64)")
    ap.add_argument("--prev-hash", default="", help="the previous record's hash (empty for the first record)")
    ap.add_argument("--public-key", required=True, action="append",
                    help="a trusted public key (base64, raw Ed25519); repeat for retired keys")
    ap.add_argument("--body-sha256", help="the Body SHA-256 printed in the PDF, to compare")
    args = ap.parse_args()

    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        print("Install the cryptography package: pip install cryptography", file=sys.stderr)
        return 2

    with open(args.body, "rb") as f:
        raw = f.read()
    body_sha256 = hashlib.sha256(raw).hexdigest()
    ok = True
    print(f"body SHA-256   {body_sha256}")
    if args.body_sha256 and args.body_sha256.lower() != body_sha256:
        print(f"MISMATCH: the PDF says {args.body_sha256}: this is not the body that was signed")
        ok = False

    message = canonical({"kind": "deployment_record",
                         "payload": {"body_sha256": body_sha256, "prev_hash": args.prev_hash or GENESIS}})
    signature = base64.b64decode(args.signature)
    signed_by = None
    for key in args.public_key:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(signature, message)
            signed_by = key
            break
        except Exception:  # wrong key or invalid signature: try the next
            continue
    if signed_by:
        print(f"signature      valid, by {signed_by}")
    else:
        print("signature      INVALID with every given key")
        ok = False

    record = json.loads(raw)
    d, src, auth = record.get("deployment", {}), record.get("source", {}), record.get("authorisation", {})
    print(f"deployment     {d.get('id')} {d.get('status')} in {d.get('environment')} at {d.get('completed_at')}")
    print(f"commit         {src.get('commit_sha')} ({src.get('ref')})")
    print(f"approved by    {', '.join(auth.get('counted_approvers') or []) or 'nobody'}"
          f" (required {auth.get('required_approvers')})")
    print("RESULT         " + ("VALID" if ok else "NOT VALID"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
