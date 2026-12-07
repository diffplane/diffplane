#!/usr/bin/env python3
"""Write or verify signed audit-log checkpoints, outside the web application.

    python scripts/audit_integrity.py checkpoint
    python scripts/audit_integrity.py verify [--anchors /path/to/audit-anchors.jsonl]

`checkpoint` records the chain head now, signs it and exports it (AUDIT_ANCHOR_FILE,
AUDIT_ANCHOR_URL) -- for cron, if the application's own periodic checkpoint is off.

`verify` walks the whole chain and checks it against every checkpoint: those in the
database and those in the anchor file. Run it from somewhere other than the
application -- a scheduled job, an auditor's machine -- with a read-only database
login, LEDGER_HMAC_KEY, and the trusted public keys (GOVERNANCE_TRUSTED_PUBLIC_KEYS,
or the signer configuration). Exit status 0 means intact, 1 means it is not.

See docs/TAMPER_EVIDENT_LEDGER.md.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("checkpoint", help="record and export a signed checkpoint now")
    verify = sub.add_parser("verify", help="verify the chain against every checkpoint")
    verify.add_argument("--anchors", help="checkpoint file exported by AUDIT_ANCHOR_FILE")
    args = parser.parse_args()

    from core.db import SessionLocal
    from services import audit_integrity

    db = SessionLocal()
    try:
        if args.command == "checkpoint":
            result = audit_integrity.write_checkpoint(db)
            print(json.dumps(result, indent=2, default=str))
            return 0 if result else 1
        anchors = audit_integrity.read_anchor_file(args.anchors) if args.anchors else None
        result = audit_integrity.verify(db, anchors=anchors)
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("valid") else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
