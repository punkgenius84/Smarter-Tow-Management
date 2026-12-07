"""Runbook create step script: fails closed, cleans up, and keeps the password private.

Runs ``deploy.sh`` in a throwaway copy of the needed files with a fake ``az`` and a
recording ``python3`` on PATH; nothing reaches Azure.
"""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy.sh"
PASSWORD = 'p"a\\ss:w/rd#?&% existing-admin-1234'
SUB = "11111111-2222-3333-4444-555555555555"
FAKE_AZ = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$AZ_LOG"
env >> "$AZ_ENV_LOG"
if [[ "$1 $2" == "account show" ]]; then
  echo "${AZ_ACTIVE_SUB}"; exit 0
fi
if [[ "$1 $2 $3" == "deployment sub create" ]]; then
  for arg in "$@"; do
    case "$arg" in
      @*poc.parameters.json) ;;
      @*) printf '%s\n' "${arg#@}" >> "$AZ_FILES"; cp "${arg#@}" "$AZ_STORE/secret.json";;
    esac
  done
  exit "${AZ_CREATE_EXIT:-0}"
fi
exit 99
"""


@pytest.fixture
def harness(tmp_path):
    real_python = shutil.which("python3")
    if real_python is None:
        pytest.skip("python3 required")
    work = tmp_path / "repo"
    (work / "infra" / "azure-poc").mkdir(parents=True)
    (work / "infra" / "azure-poc" / "main.bicep").write_text("// stub\n")
    (work / "infra" / "azure-poc" / "poc.parameters.json").write_text("{}\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("az", FAKE_AZ),
        (
            "python3",
            (
                '#!/usr/bin/env bash\nprintf \'python3 %s\\n\' "$*" >> "$AZ_LOG"\n'
                f'env >> "$AZ_ENV_LOG"\nexec {real_python} "$@"\n'
            ),
        ),
    ):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    store = tmp_path / "store"
    store.mkdir()

    def run(*args, stdin=PASSWORD + "\n", **extra):
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "AZ_LOG": str(tmp_path / "argv.log"),
            "AZ_ENV_LOG": str(tmp_path / "env.log"),
            "AZ_FILES": str(tmp_path / "files.log"),
            "AZ_STORE": str(store),
            "STM_POC_PG_ADMIN_PASSWORD": PASSWORD,  # inherited; must not reach children
            "AZ_ACTIVE_SUB": SUB,
            **extra,
        }
        result = subprocess.run(
            ["bash", str(SCRIPT), *args],
            cwd=work,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

        def read(name):
            path = tmp_path / name
            return path.read_text() if path.exists() else ""

        return (
            result,
            read("argv.log"),
            read("env.log"),
            read("files.log").split(),
            store,
        )

    return run


def test_phase2_create_passes_params_and_keeps_password_private(harness):
    result, argv, child_env, temp_files, store = harness("2", "abc123", SUB, "0123abcd")
    assert result.returncode == 0, result.stderr
    create = next(
        line for line in argv.splitlines() if line.startswith("deployment sub")
    )
    assert "--name stm-poc-phase2-centralus-abc123" in create
    assert "--location centralus" in create
    assert f"--subscription {SUB}" in create
    assert "deployApps=true imageTag=0123abcd" in create
    # The temp parameters file was valid JSON holding the exact password ...
    saved = json.loads((store / "secret.json").read_text())
    assert saved["parameters"]["postgresAdminPassword"]["value"] == PASSWORD
    # ... and is gone; the password never appeared in any argv or child environment.
    assert temp_files and not any(Path(f).exists() for f in temp_files)
    assert PASSWORD not in argv and "python3 -c" in argv
    assert child_env and PASSWORD not in child_env
    assert "STM_POC_PG_ADMIN_PASSWORD" not in child_env


def test_phase1_create_uses_deploy_apps_false(harness):
    result, argv, *_ = harness("1", "abc123", SUB)
    assert result.returncode == 0, result.stderr
    create = next(
        line for line in argv.splitlines() if line.startswith("deployment sub")
    )
    assert "--name stm-poc-phase1-centralus-abc123" in create
    assert create.rstrip().endswith("deployApps=false")


def test_failed_deployment_exits_non_zero_and_cleans_up(harness):
    result, _, _, temp_files, _ = harness(
        "2", "abc123", SUB, "0123abcd", AZ_CREATE_EXIT="1"
    )
    assert result.returncode != 0
    assert "succeeded" not in result.stdout
    assert temp_files and not any(Path(f).exists() for f in temp_files)


@pytest.mark.parametrize("stdin", ["\n", ""])
def test_empty_password_refuses_before_any_az_call(harness, stdin):
    result, argv, _, temp_files, _ = harness(
        "2", "abc123", SUB, "0123abcd", stdin=stdin
    )
    assert result.returncode != 0
    assert "deployment sub" not in argv
    assert not temp_files


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("3", "abc123", SUB),
        ("1", "ABC", SUB),
        ("1", "abc123"),  # subscription required
        ("1", "abc123", "not-a-uuid"),
        ("1", "abc123", "00000000-0000-0000-0000-000000000000"),
        ("1", "abc123", SUB, "0123abcd"),  # phase 1 takes no tag
        ("2", "abc123", SUB),  # phase 2 needs a tag
        ("2", "abc123", SUB, "latest"),
        ("2", "abc123", SUB, "0123ABCD"),
    ],
)
def test_bad_arguments_refuse_before_any_az_call(harness, args):
    result, argv, *_ = harness(*args)
    assert result.returncode == 2 and argv == ""


def test_mismatched_active_subscription_refuses_before_any_create(harness):
    other = "99999999-8888-7777-6666-555555555555"
    result, argv, _, temp_files, _ = harness(
        "2", "abc123", SUB, "0123abcd", AZ_ACTIVE_SUB=other
    )
    assert result.returncode != 0
    assert "deployment sub create" not in argv
    assert not temp_files  # refused before the password prompt or temp file
    assert other in result.stderr and SUB in result.stderr


def test_subscription_id_is_case_insensitive(harness):
    result, argv, *_ = harness("1", "abc123", SUB.upper())
    assert result.returncode == 0, result.stderr
    assert f"--subscription {SUB}" in argv
