"""Verify the Terraform state ledger from outside the application.

    python -m plugins.tfstate_backend.verify                 # every workspace
    python -m plugins.tfstate_backend.verify --workspace production-net

Reads the store (TFSTATE_DATABASE_URL; a read-only login is enough) and, when
DATABASE_URL is set, Diffplane's audit log, whose chain is checkpointed outside both
databases. Compares every version's content, chain and signature, each workspace's
settings, and the version hashes the audit log recorded: a version deleted from the
end of a workspace, or history rebuilt with LEDGER_HMAC_KEY, contradicts the audit
log. Also reports whether the database still keeps history append-only.

Needs LEDGER_HMAC_KEY and the trusted public keys (GOVERNANCE_SIGNING_KEY, or
SIGNER_BACKEND=vault-transit, and/or GOVERNANCE_TRUSTED_PUBLIC_KEYS). Schedule it
and alert on a non-zero exit, as with scripts/audit_integrity.py.

Exit codes: 0 intact, 1 problems found, 2 could not verify.
"""

import argparse
import json
import os
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", help="only this workspace")
    args = parser.parse_args(argv)

    os.environ.setdefault("SESSION_SECRET", "verify-only")  # core imports need one; nothing is signed here
    try:
        from plugins.tfstate_backend import db as state_db
        from plugins.tfstate_backend import integrity
    except Exception as e:  # noqa: BLE001
        print(f"tfstate verify: cannot load the plugin: {e}", file=sys.stderr)
        return 2
    if not state_db.configured():
        print("tfstate verify: TFSTATE_DATABASE_URL is not set", file=sys.stderr)
        return 2
    if not integrity.can_verify_signatures():
        print("tfstate verify: no trusted public key configured; signatures cannot be checked", file=sys.stderr)
        return 2

    main_db = None
    if os.getenv("DATABASE_URL"):
        try:
            from core.db import SessionLocal
            main_db = SessionLocal()
        except Exception as e:  # noqa: BLE001
            print(f"tfstate verify: Diffplane's audit log is unavailable ({e}); checking the store alone",
                  file=sys.stderr)
    db = state_db.session()
    try:
        if args.workspace:
            report = integrity.verify_workspace(db, args.workspace, main_db)
        else:
            report = integrity.verify_all(db, main_db)
    except Exception as e:  # noqa: BLE001
        print(f"tfstate verify: {e}", file=sys.stderr)
        return 2
    finally:
        db.close()
        if main_db is not None:
            main_db.close()
    print(json.dumps(report, indent=2, default=str))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
