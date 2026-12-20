#!/usr/bin/env python3
"""Print the CHANGELOG.md section of one version, for its GitHub release.

    python3 scripts/release_notes.py 0.5.0 > notes.md

Exits 1, naming the problem, if CHANGELOG.md has no "## <version>" section or the
section is empty: a release is not published without its notes."""

import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def section(text: str, version: str) -> str:
    match = re.search(rf"^## {re.escape(version)}[ \t]*\n(.*?)(?=^## |\Z)", text, flags=re.M | re.S)
    if not match:
        raise LookupError(f'CHANGELOG.md has no "## {version}" section')
    body = match.group(1).strip()
    if not body:
        raise LookupError(f'the "## {version}" section of CHANGELOG.md is empty')
    return body


def main(argv: list) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        print(section(CHANGELOG.read_text(encoding="utf-8"), argv[1]))
    except LookupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
