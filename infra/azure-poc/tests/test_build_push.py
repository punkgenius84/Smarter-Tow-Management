"""Runbook step 5 workstation script: exact commit, clean tree, right subscription and
registry, committed-files-only context, Entra login, verified push, cleanup.

Uses a real throwaway git repository and fake ``az``/``docker`` on PATH; nothing reaches
Azure or a Docker daemon.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "build-push.sh"
SUB = "11111111-2222-3333-4444-555555555555"
FAKE_AZ = r"""#!/usr/bin/env bash
printf 'az %s\n' "$*" >> "$LOG"
nl=$'\n'; [[ -n "${CRLF:-}" ]] && nl=$'\r\n'
case "$1 $2" in
  "account show") printf '%s%s' "$ACTIVE_SUB" "$nl"; exit 0;;
  "acr show") printf '%s\t%s\t%s\t%s%s' "$ACR_RG" "$ACR_ADMIN" "$ACR_LOGIN" "$ACR_MODE" "$nl"; exit 0;;
  "acr login") exit "${LOGIN_EXIT:-0}";;
  "acr repository")
    [[ -f "$PUSHED" ]] && while read -r t; do printf '%s%s' "$t" "$nl"; done < "$PUSHED"
    exit 0;;
esac
exit 99
"""
FAKE_DOCKER = r"""#!/usr/bin/env bash
printf 'docker %s\n' "$*" >> "$LOG"
case "$1" in
  info) exit "${DOCKER_INFO_EXIT:-0}";;
  build)
    ctx="${@: -1}"; printf '%s\n' "$ctx" > "$CTX_FILE"
    (cd "$ctx" && find . -type f | sort) > "$CTX_LIST"
    exit "${BUILD_EXIT:-0}";;
  push)
    [[ -n "${PUSH_EXIT:-}" ]] && exit "$PUSH_EXIT"
    [[ -z "${SKIP_RECORD:-}" ]] && printf '%s\n' "${2##*:}" >> "$PUSHED"
    exit 0;;
  logout) exit 0;;
esac
exit 99
"""


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def env_repo(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git required")
    repo = tmp_path / "repo"
    (repo / "backend" / "app").mkdir(parents=True)
    _git(tmp_path, "init", "-q", str(repo))
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text("backend/**/__pycache__/\n")
    (repo / "backend" / "Dockerfile").write_text("FROM scratch\n")
    (repo / "backend" / "app" / "main.py").write_text("x = 1\n")
    (repo / "docs").mkdir()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("az", FAKE_AZ), ("docker", FAKE_DOCKER)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def run(*args, **extra):
        head = _git(repo, "rev-parse", "HEAD")
        argv = args if args else ("abc123", SUB, head)
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(tmp_path / "calls.log"),
            "PUSHED": str(tmp_path / "pushed"),
            "CTX_FILE": str(tmp_path / "ctx"),
            "CTX_LIST": str(tmp_path / "ctx-list"),
            "ACTIVE_SUB": SUB,
            "ACR_RG": "stm-poc-abc123-rg",
            "ACR_ADMIN": "false",
            "ACR_LOGIN": "stmpocabc123acr.azurecr.io",
            "ACR_MODE": "LegacyRegistryPermissions",
            **extra,
        }
        result = subprocess.run(
            ["bash", str(SCRIPT), *argv],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        def read(name):
            p = tmp_path / name
            return p.read_text() if p.exists() else ""

        return result, read("calls.log"), read("ctx").strip(), read("ctx-list"), head

    run.repo = repo
    return run


def _lines(log, prefix):
    return [line for line in log.splitlines() if line.startswith(prefix)]


def test_builds_from_archive_and_pushes_verified_tag(env_repo):
    result, log, ctx, ctx_list, head = env_repo()
    assert result.returncode == 0, result.stderr
    tag = head[:7]
    image = f"stmpocabc123acr.azurecr.io/stm-api:{tag}"
    order = [line.split()[0] + " " + line.split()[1] for line in log.splitlines()]
    assert order == [
        "az account",
        "az acr",  # show
        "docker info",
        "docker build",
        "az acr",  # login
        "docker push",
        "az acr",  # repository show-tags
        "docker logout",
    ]
    build = _lines(log, "docker build")[0]
    assert "--platform linux/amd64" in build and f"-t {image}" in build
    assert f"docker push {image}" in log
    assert f"az acr login --subscription {SUB} --name stmpocabc123acr" in log
    # Context came from git archive (a temp dir, not the checkout) and is gone afterwards.
    assert ctx and not ctx.startswith(str(env_repo.repo)) and not Path(ctx).exists()
    assert "./Dockerfile" in ctx_list and "./app/main.py" in ctx_list
    assert f"--image-tag {tag}" in result.stdout


def test_works_with_windows_crlf_az_output(env_repo):
    result, *_ = env_repo(CRLF="1")
    assert result.returncode == 0, result.stderr


def test_wrong_commit_refuses_before_any_az_call(env_repo):
    result, log, *_ = env_repo("abc123", SUB, "f" * 40)
    assert result.returncode == 1 and log == ""


def test_modified_tracked_file_refuses(env_repo):
    (env_repo.repo / "backend" / "app" / "main.py").write_text("x = 2\n")
    result, log, *_ = env_repo()
    assert result.returncode == 1 and log == ""


def test_untracked_backend_file_refuses(env_repo):
    (env_repo.repo / "backend" / "app" / "sneaky.py").write_text("print(1)\n")
    result, log, *_ = env_repo()
    assert result.returncode == 1 and log == ""


def test_untracked_files_outside_backend_and_ignored_caches_are_fine(env_repo):
    (env_repo.repo / "poc-prices.json").write_text("{}")
    cache = env_repo.repo / "backend" / "app" / "__pycache__"
    cache.mkdir()
    (cache / "m.pyc").write_bytes(b"x")
    result, *_ = env_repo()
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (
            {"ACTIVE_SUB": "99999999-8888-7777-6666-555555555555"},
            "active Azure subscription",
        ),
        ({"ACR_RG": "some-other-rg"}, "isn't in stm-poc-abc123-rg"),
        ({"ACR_ADMIN": "true"}, "admin user enabled"),
        ({"ACR_LOGIN": "evil.example.com"}, "unexpected login server"),
        ({"ACR_MODE": "AbacRepositoryPermissions"}, "role assignment mode"),
        ({"ACR_MODE": ""}, "role assignment mode is 'unknown'"),
        ({"ACR_MODE": "None"}, "role assignment mode"),
        ({"DOCKER_INFO_EXIT": "1"}, "Docker isn't running"),
    ],
)
def test_preconditions_refuse_before_build_or_login(env_repo, extra, expected):
    result, log, *_ = env_repo(**extra)
    assert result.returncode == 1
    assert expected in result.stderr
    assert (
        "docker build" not in log
        and "acr login" not in log
        and "docker push" not in log
    )


@pytest.mark.parametrize(
    ("extra", "logged_in"),
    [
        ({"BUILD_EXIT": "1"}, False),
        ({"LOGIN_EXIT": "1"}, False),
        ({"PUSH_EXIT": "1"}, True),
    ],
)
def test_failures_exit_non_zero_and_clean_up(env_repo, extra, logged_in):
    result, log, ctx, *_ = env_repo(**extra)
    assert result.returncode != 0
    assert "STEP 5 DONE" not in result.stdout
    assert ctx and not Path(ctx).exists()
    assert ("docker logout" in log) is logged_in


def test_tag_missing_after_push_fails(env_repo):
    result, log, ctx, *_ = env_repo(SKIP_RECORD="1")
    assert result.returncode == 1
    assert "isn't listed" in result.stderr and "docker logout" in log
    assert not Path(ctx).exists()


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("abc123", SUB),
        ("ABC", SUB, "a" * 40),
        ("abc123", "nope", "a" * 40),
        ("abc123", "00000000-0000-0000-0000-000000000000", "a" * 40),
        ("abc123", SUB, "de1b2b3"),  # full SHA required
    ],
)
def test_bad_arguments_refuse(env_repo, args):
    if args == ():
        result = subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=env_repo.repo,
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        result, *_ = env_repo(*args)
    assert result.returncode == 2
