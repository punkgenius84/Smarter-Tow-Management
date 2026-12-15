"""Fail if tracked files hold a likely secret that isn't in .secrets.baseline.

detect-secrets' own hook also fails when a known (baseline) value only moved to another
line, which would turn every unrelated edit red. This compares by file and hashed value
instead, so only a new value fails. Lockfiles are skipped: they hold package hashes, not
secrets. The baseline itself is skipped: it holds the hashes of known findings. Run from the repository root:  python scripts/check-secrets.py

A false positive goes in the baseline with:
  detect-secrets scan $(git ls-files | grep -v -e '^\\.secrets\\.baseline$' -e '\\.lock$' -e 'package-lock\\.json$') \\
      > .secrets.baseline
after a person has checked that the new finding really isn't a secret.
"""

import json
import subprocess
import sys


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], check=True, capture_output=True, text=True)
    return [
        name
        for name in out.stdout.splitlines()
        if name
        and name != ".secrets.baseline"
        and not name.endswith(".lock")
        and not name.endswith("package-lock.json")
    ]


def findings(results: dict) -> set[tuple[str, str, str]]:
    return {
        (path, item["type"], item["hashed_secret"])
        for path, items in results.items()
        for item in items
    }


def main() -> int:
    with open(".secrets.baseline", encoding="utf-8") as handle:
        known = findings(json.load(handle)["results"])
    scan = subprocess.run(
        ["detect-secrets", "scan", *tracked_files()],
        check=True,
        capture_output=True,
        text=True,
    )
    current = json.loads(scan.stdout)["results"]
    new = sorted(findings(current) - known)
    if not new:
        print("No new secrets found.")
        return 0
    lines = {
        (path, item["type"], item["hashed_secret"]): item.get("line_number")
        for path, items in current.items()
        for item in items
    }
    print("Possible secrets that aren't in .secrets.baseline:")
    for key in new:
        print(f"  {key[0]}:{lines.get(key)}  {key[1]}")
    print("Remove the value (use an environment variable or secret store), or, if a person")
    print("has checked it isn't a secret, regenerate .secrets.baseline (see this script).")
    return 1


if __name__ == "__main__":
    sys.exit(main())
