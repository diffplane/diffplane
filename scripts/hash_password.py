#!/usr/bin/env python3
"""Generate hashed entries for BASIC_AUTH_USERS.

    python scripts/hash_password.py admin adminpass admin
    python scripts/hash_password.py --all          # hash the current env value

The output is a `username:hash:role` triple. Hashes use `.` as their internal
separator and contain no `$` or `:`, so they survive docker-compose interpolation,
.env parsing and shell expansion unchanged.

Passwords remain readable to whoever can read the environment until you replace them,
so treat the plaintext you paste here as compromised and rotate it.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.crypto import hash_password, is_hashed  # noqa: E402


def main() -> int:
    args = sys.argv[1:]

    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    if args[0] == "--all":
        current = os.getenv("BASIC_AUTH_USERS", "")
        if not current:
            print("BASIC_AUTH_USERS is not set", file=sys.stderr)
            return 1
        out = []
        for entry in current.split(","):
            parts = entry.strip().split(":")
            if len(parts) != 3:
                print(f"skipping malformed entry: {entry!r}", file=sys.stderr)
                continue
            username, password, role = parts
            if is_hashed(password):
                out.append(entry.strip())
                continue
            out.append(f"{username}:{hash_password(password)}:{role}")
        print("BASIC_AUTH_USERS=" + ",".join(out))
        return 0

    if len(args) != 3:
        print("usage: hash_password.py <username> <password> <role>", file=sys.stderr)
        return 1

    username, password, role = args
    print(f"{username}:{hash_password(password)}:{role}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
