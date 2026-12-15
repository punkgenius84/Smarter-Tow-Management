"""The restore drill picks pg_dump and pg_restore of the server's own major version.

ChatGPT's review of #100: an older pg_dump can't dump a newer server, and the drill must
also check pg_restore. Fake tools stand in for the real ones.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "restore_drill.py"


@pytest.fixture(scope="module")
def drill():
    spec = importlib.util.spec_from_file_location("restore_drill", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tools(folder: Path, dump: int, restore: int) -> str:
    folder.mkdir(parents=True)
    for name, major in (("pg_dump", dump), ("pg_restore", restore)):
        tool = folder / name
        tool.write_text(f"#!/bin/sh\necho '{name} (PostgreSQL) {major}.3'\n")
        tool.chmod(0o755)
    return str(folder)


def test_matching_tools_are_used(drill, tmp_path) -> None:
    folder = _tools(tmp_path / "pg16", 16, 16)
    assert drill.pick_tools(folder, 16) == (
        os.path.join(folder, "pg_dump"), os.path.join(folder, "pg_restore"))


@pytest.mark.parametrize(("dump", "restore"), [(15, 15), (17, 17), (16, 15), (16, 17)])
def test_any_other_version_is_refused_before_anything_is_created(
    drill, tmp_path, dump, restore
) -> None:
    folder = _tools(tmp_path / "pg", dump, restore)
    with pytest.raises(SystemExit) as refused:
        drill.pick_tools(folder, 16)
    message = str(refused.value)
    assert "PostgreSQL 16" in message and f"pg_dump {dump}, pg_restore {restore}" in message
    assert "Nothing was created" in message


def test_a_folder_without_the_tools_is_refused(drill, tmp_path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(SystemExit, match="needs pg_dump and pg_restore 16"):
        drill.pick_tools(str(tmp_path / "empty"), 16)
