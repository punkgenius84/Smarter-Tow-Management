"""Print pip-audit ``--ignore-vuln`` arguments for unexpired entries in audit-ignores.txt.

Run from the repository root:  python -I scripts/pip-audit-ignores.py
CI passes the output to pip-audit. An expired entry is reported on stderr and not ignored,
so the scan fails again once its date passes. A malformed entry, or one that expires more
than MAX_DAYS ahead, fails this script (and so the CI step).
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date, timedelta
from pathlib import Path

DEFAULT_FILE = Path(__file__).with_name("audit-ignores.txt")
MAX_DAYS = 90
_ID = re.compile(r"^(CVE-\d{4}-\d{4,}|GHSA(-[23456789cfghjmpqrvwx]{4}){3}|PYSEC-\d{4}-\d+)$")


def ignore_args(text: str, today: date) -> tuple[list[str], list[str]]:
    """The ``--ignore-vuln`` arguments to use, and a note for each expired entry."""
    args: list[str] = []
    notes: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(maxsplit=2)
        if len(parts) < 3 or not _ID.match(parts[0]):
            raise ValueError(f"line {number}: expected '<advisory id> <YYYY-MM-DD> <reason>'")
        try:
            expires = date.fromisoformat(parts[1])
        except ValueError as exc:
            raise ValueError(f"line {number}: bad expiry date {parts[1]!r}") from exc
        if expires > today + timedelta(days=MAX_DAYS):
            raise ValueError(f"line {number}: expiry is more than {MAX_DAYS} days ahead")
        if expires <= today:
            notes.append(f"{parts[0]} expired on {expires}; it is no longer ignored.")
            continue
        args += ["--ignore-vuln", parts[0]]
    return args, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    options = parser.parse_args(argv)
    try:
        args, notes = ignore_args(options.file.read_text(encoding="utf-8"), options.today)
    except ValueError as exc:
        print(f"{options.file}: {exc}", file=sys.stderr)
        return 1
    for note in notes:
        print(note, file=sys.stderr)
    print(" ".join(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
