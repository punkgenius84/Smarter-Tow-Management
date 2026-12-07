"""Runbook step 4 script: fails closed, cleans up, and keeps the password off argv.

A fake ``az`` on PATH records every argument vector and stores each secret's value from
its ``--file``; nothing reaches Azure.
"""

import os
import shutil
import stat
import subprocess
import urllib.parse
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "put-secrets.sh"
PASSWORD = "p@ss:w/rd#?&% existing-admin-1234"
SUB = "11111111-2222-3333-4444-555555555555"
FAKE_AZ = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$AZ_LOG"
env >> "$AZ_ENV_LOG"
if [[ "$1 $2" == "account show" ]]; then
  echo "${AZ_ACTIVE_SUB}"; exit 0
fi
if [[ "$1 $2 $3" == "deployment sub show" ]]; then
  [[ -n "${AZ_FAIL_SHOW:-}" ]] && exit 1
  echo "stm-poc-abc123-pg.postgres.database.azure.com"; exit 0
fi
if [[ "$1 $2 $3" == "keyvault secret set" ]]; then
  name=""; file=""
  while [[ $# -gt 0 ]]; do
    case "$1" in --name) name="$2"; shift;; --file) file="$2"; shift;; esac; shift
  done
  [[ "$name" == "${AZ_FAIL_ON:-}" ]] && exit 1
  printf '%s\n' "$file" >> "$AZ_FILES"
  cp "$file" "$AZ_STORE/$name"; exit 0
fi
exit 99
"""


@pytest.fixture
def harness(tmp_path):
    if shutil.which("python3") is None:
        pytest.skip("python3 required")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    az = bin_dir / "az"
    az.write_text(FAKE_AZ)
    az.chmod(az.stat().st_mode | stat.S_IEXEC)
    # Record python3's arguments too: the password must not reach any process's argv.
    py = bin_dir / "python3"
    py.write_text(
        '#!/usr/bin/env bash\nprintf \'python3 %s\\n\' "$*" >> "$AZ_LOG"\n'
        'env >> "$AZ_ENV_LOG"\n'
        f'exec {shutil.which("python3")} "$@"\n'
    )
    py.chmod(py.stat().st_mode | stat.S_IEXEC)
    store = tmp_path / "store"
    store.mkdir()

    def run(*args, stdin=PASSWORD + "\n", inherited=PASSWORD, **extra):
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "AZ_LOG": str(tmp_path / "argv.log"),
            "AZ_ENV_LOG": str(tmp_path / "env.log"),
            "AZ_FILES": str(tmp_path / "files.log"),
            "AZ_STORE": str(store),
            "AZ_ACTIVE_SUB": SUB,
            **extra,
        }
        env.pop("STM_POC_PG_ADMIN_PASSWORD", None)
        if inherited is not None:  # simulate an operator who exported it anyway
            env["STM_POC_PG_ADMIN_PASSWORD"] = inherited
        result = subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )
        log = tmp_path / "argv.log"
        env_log = tmp_path / "env.log"
        files = tmp_path / "files.log"
        harness.child_env = env_log.read_text() if env_log.exists() else ""
        return (
            result,
            log.read_text() if log.exists() else "",
            files.read_text().split() if files.exists() else [],
            store,
        )

    harness = run
    harness.child_env = ""
    return run


def test_writes_all_secrets_without_password_on_argv(harness):
    result, argv, temp_files, store = harness("abc123", SUB)
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in store.iterdir()) == sorted(
        [
            "app-password",
            "auth-csrf-key",
            "auth-mfa-key",
            "auth-rate-limit-key",
            "database-url",
            "db-admin-url",
            "migration-database-url",
            "migrator-password",
        ]
    )
    admin_url = (store / "db-admin-url").read_text()
    assert urllib.parse.quote(PASSWORD, safe="") in admin_url
    assert PASSWORD not in argv  # never an argument to az or python3
    assert "python3 -c" in argv  # the python3 wrapper really was used
    assert harness.child_env  # children ran and their environments were recorded
    assert PASSWORD not in harness.child_env  # not in any child's environment either
    assert "STM_POC_PG_ADMIN_PASSWORD" not in harness.child_env
    assert "--vault-name stmpocabc123kv" in argv
    assert all(
        f"--subscription {SUB}" in line
        for line in argv.splitlines()
        if line.startswith(("keyvault", "deployment"))
    )
    assert temp_files and not any(Path(f).exists() for f in temp_files)
    assert PASSWORD not in result.stdout + result.stderr


def test_a_failed_secret_write_stops_the_script(harness):
    result, _argv, temp_files, store = harness("abc123", SUB, AZ_FAIL_ON="db-admin-url")
    assert result.returncode != 0
    names = {p.name for p in store.iterdir()}
    assert "db-admin-url" not in names
    assert not names & {"migration-database-url", "database-url", "auth-mfa-key"}
    assert "Wrote 8 secrets" not in result.stdout
    assert not any(Path(f).exists() for f in temp_files)


def test_unreadable_phase1_output_writes_nothing(harness):
    result, argv, _, store = harness("abc123", SUB, AZ_FAIL_SHOW="1")
    assert result.returncode != 0
    assert not list(store.iterdir())
    assert "keyvault secret set" not in argv


@pytest.mark.parametrize("stdin", ["\n", ""])
def test_empty_password_refuses_before_any_az_call(harness, stdin):
    result, argv, _, store = harness("abc123", SUB, stdin=stdin)
    assert result.returncode != 0
    assert "deployment sub show" not in argv and "keyvault" not in argv
    assert not list(store.iterdir())


@pytest.mark.parametrize(
    "args",
    [
        ("",),
        ("ABC", SUB),
        ("ab", SUB),
        ("abc123456", SUB),
        ("a;b", SUB),
        ("abc123",),
        ("abc123", "not-a-uuid"),
        ("abc123", "00000000-0000-0000-0000-000000000000"),
    ],
)
def test_bad_arguments_refuse(harness, args):
    result, argv, _, _ = harness(*args)
    assert result.returncode == 2 and argv == ""


def test_mismatched_active_subscription_writes_nothing(harness):
    other = "99999999-8888-7777-6666-555555555555"
    result, argv, _, store = harness("abc123", SUB, AZ_ACTIVE_SUB=other)
    assert result.returncode != 0
    assert "keyvault" not in argv and "deployment" not in argv
    assert not list(store.iterdir())
