"""The dated pip-audit ignore list (``scripts/pip-audit-ignores.py``) used by CI."""

from __future__ import annotations

import runpy
from datetime import date
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "pip-audit-ignores.py"
ignore_args = runpy.run_path(str(SCRIPT))["ignore_args"]


def test_an_entry_applies_until_its_expiry_date() -> None:
    text = "# comment\n\nCVE-2026-137940 2027-01-24 no fixed release yet\n"
    assert ignore_args(text, date(2027, 1, 23)) == (["--ignore-vuln", "CVE-2026-137940"], [])
    args, notes = ignore_args(text, date(2027, 1, 24))
    assert args == [] and "expired" in notes[0]


@pytest.mark.parametrize(
    "line",
    [
        "CVE-2026-137940 2027-01-24",  # no reason
        "not-an-id 2027-01-24 reason",
        "CVE-2026-137940 24/01/2027 reason",
        "CVE-2026-137940 2027-12-31 more than 90 days ahead",
    ],
)
def test_bad_or_open_ended_entries_are_refused(line: str) -> None:
    with pytest.raises(ValueError):
        ignore_args(line, date(2026, 12, 25))


def test_the_committed_list_is_valid_and_short_lived() -> None:
    text = SCRIPT.with_name("audit-ignores.txt").read_text(encoding="utf-8")
    ignore_args(text, date(2026, 12, 25))  # raises if malformed or open-ended
