"""GitHub Actions image route: owner-run setup/dispatch script, idempotent cleanup, and
the manual workflow. Fake, stateful ``az`` and ``gh`` on PATH; nothing reaches Azure or
GitHub.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parents[1]
SETUP = HERE / "image-build.sh"
CLEANUP = HERE / "image-build-cleanup.sh"
WORKFLOW = HERE.parents[1] / ".github" / "workflows" / "azure-poc-image.yml"
SUB = "11111111-2222-3333-4444-555555555555"
SHA = "de1b2b3e06381c5d1a46cce05caa775483f7d16d"  # real 40-char merge commit of #84
PRINCIPAL = "aaaaaaaa-0000-4000-8000-000000000001"
CLIENT = "bbbbbbbb-0000-4000-8000-000000000002"
TENANT = "cccccccc-0000-4000-8000-000000000003"
ACR_ID = f"/subscriptions/{SUB}/resourceGroups/stm-poc-abc123-rg/providers/Microsoft.ContainerRegistry/registries/stmpocabc123acr"

FAKE_AZ = r"""#!/usr/bin/env bash
printf 'az %s\n' "$*" >> "$LOG"
S="$STATE"
case "$1 $2" in
  "account show") echo "$ACTIVE_SUB"; exit 0;;
  "acr show")
    if [[ "$*" == *roleAssignmentMode* ]]; then
      printf '%s\t%s\t%s\t%s\t%s\n' "$ACR_ID" "$ACR_RG" "$ACR_ADMIN" "$ACR_LOGIN" "$ACR_MODE"
    else echo "$ACR_ID"; fi; exit 0;;
  "acr repository") [[ -f "$S/pushed" ]] && cat "$S/pushed"; exit 0;;
  "identity show")
    if [[ -n "${ID_SHOW_FORBIDDEN:-}" ]]; then
      echo "ERROR: (AuthorizationFailed) The client does not have authorization" >&2; exit 1
    fi
    if [[ ! -f "$S/identity" ]]; then
      echo "ERROR: (ResourceNotFound) The Resource 'Microsoft.ManagedIdentity/userAssignedIdentities/x' was not found." >&2
      exit 3
    fi
    if [[ "$*" == *"principalId, clientId"* ]]; then printf '%s\t%s\t%s\n' "$PRINCIPAL" "$CLIENT" "$TENANT"
    elif [[ "$*" == *principalId* ]]; then echo "$PRINCIPAL"; fi; exit 0;;
  "identity create") touch "$S/identity"; echo create-identity >> "$S/creates"; exit 0;;
  "identity delete") rm -f "$S/identity" "$S/fic"; exit 0;;  # FICs go with the identity
esac
case "$1 $2 $3" in
  "identity federated-credential show") [[ -f "$S/fic" ]] || exit 3; cat "$S/fic"; exit 0;;
  "identity federated-credential create")
    for ((i=1;i<=$#;i++)); do [[ "${!i}" == --subject ]] && { j=$((i+1)); echo "${!j}" > "$S/fic"; }; done
    echo create-fic >> "$S/creates"; exit 0;;
  "identity federated-credential delete") rm -f "$S/fic"; exit 0;;
  "role assignment list")
    if [[ "$*" == *"length(@)"* ]]; then [[ -f "$S/role" ]] && echo 1 || echo 0
    else [[ -f "$S/role" ]] && echo "/role/assignment/1"; fi; exit 0;;
  "role assignment create") touch "$S/role"; echo create-role >> "$S/creates"; exit 0;;
  "role assignment delete") rm -f "$S/role"; exit 0;;
esac
exit 99
"""

FAKE_GH = r"""#!/usr/bin/env bash
printf 'gh %s\n' "$*" >> "$LOG"
S="$STATE"
case "$1 $2" in
  "auth status")
    [[ -n "${GH_AUTH_FAIL_AFTER_DISPATCH:-}" && -f "$S/dispatched" ]] && exit 1
    exit "${GH_AUTH_EXIT:-0}";;
  "secret set") cat > "$S/secret-$3"; cp "$S/secret-$3" "$S/received-$3"; exit 0;;
  "secret list") for f in "$S"/secret-*; do [[ -e "$f" ]] && echo "${f##*/secret-}"; done; exit 0;;
  "secret delete") rm -f "$S/secret-$3"; exit 0;;
  "workflow run") touch "$S/dispatched"; exit 0;;
  "run list")
    [[ -f "$S/dispatched" && -z "${NO_RUN:-}" ]] && echo "4242 https://github.com/x/actions/runs/4242"
    exit 0;;
  "run watch")
    if [[ "${RUN_EXIT:-0}" == 0 && -z "${SKIP_PUSH:-}" ]]; then echo "$TAG" > "$S/pushed"; fi
    exit "${RUN_EXIT:-0}";;
esac
if [[ "$1" == api ]]; then
  case "$2" in
    repos/punkgenius84/Smarter-Tow-Management)
      echo "punkgenius84/Smarter-Tow-Management punkgenius84 244138932 Smarter-Tow-Management 1469509261";;
    */actions/oidc/customization/sub) echo "${OIDC_DEFAULT:-true}";;
    */commits/main) echo "$MAIN_SHA";;
    */contents/*) [[ -n "${NO_WORKFLOW:-}" ]] && exit 1; echo azure-poc-image.yml;;
    *) exit 98;;
  esac
  exit 0
fi
exit 99
"""


@pytest.fixture
def harness(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("az", FAKE_AZ), ("gh", FAKE_GH)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    state = tmp_path / "state"
    state.mkdir()
    # The setup script checks that its own checkout is exactly the reviewed commit and
    # clean, so run copies of both scripts from a throwaway git repository.
    repo = tmp_path / "repo"
    (repo / "infra" / "azure-poc").mkdir(parents=True)
    for script in (SETUP, CLEANUP):
        shutil.copy(script, repo / "infra" / "azure-poc" / script.name)
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "config", "user.email", "t@example.invalid"], check=True)
    subprocess.run([*git, "config", "user.name", "t"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "scripts"], check=True)
    sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    (tmp_path / "bin" / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (tmp_path / "bin" / "sleep").chmod(0o755)

    def run(script, *args, **extra):
        script = repo / "infra" / "azure-poc" / Path(script).name
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(tmp_path / "calls.log"),
            "STATE": str(state),
            "ACTIVE_SUB": SUB,
            "ACR_ID": ACR_ID,
            "ACR_RG": "stm-poc-abc123-rg",
            "ACR_ADMIN": "false",
            "ACR_LOGIN": "stmpocabc123acr.azurecr.io",
            "ACR_MODE": "LegacyRegistryPermissions",
            "PRINCIPAL": PRINCIPAL,
            "CLIENT": CLIENT,
            "TENANT": TENANT,
            "MAIN_SHA": sha,
            "TAG": sha[:7],
            **extra,
        }
        result = subprocess.run(
            ["bash", str(script), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        log = tmp_path / "calls.log"
        return result, (log.read_text() if log.exists() else "")

    run.state = state
    run.repo = repo
    run.sha = sha
    return run


def _setup(harness, **extra):
    return harness(SETUP, "abc123", SUB, harness.sha, **extra)


def test_full_run_creates_dispatches_verifies_and_cleans_up(harness):
    result, log = _setup(harness)
    assert result.returncode == 0, result.stderr
    tag = harness.sha[:7]
    assert f"STEP 5 DONE: stm-api:{tag}" in result.stdout
    assert result.stdout.index("CLEAN:") < result.stdout.index("STEP 5 DONE")
    assert f"--image-tag {tag}" in result.stdout
    assert "https://github.com/x/actions/runs/4242" in result.stdout
    # Scope of what was created.
    assert (
        "identity create --subscription" in log and "-n stm-poc-abc123-build-id" in log
    )
    # GitHub's immutable subject format (repo created after 2026-07-15), IDs read live.
    assert (
        "--subject repo:punkgenius84@244138932/Smarter-Tow-Management@1469509261"
        ":ref:refs/heads/main" in log
    )
    assert "--subject repo:punkgenius84/Smarter-Tow-Management:" not in log
    assert "--issuer https://token.actions.githubusercontent.com" in log
    assert (
        f"--scope {ACR_ID}" in log
        and "--role 8311e382-0749-4cb8-b61a-304f252e45ec" in log
    )
    assert "--assignee-principal-type ServicePrincipal" in log
    assert (
        f"gh workflow run azure-poc-image.yml --repo punkgenius84/Smarter-Tow-Management --ref main -f commit={harness.sha} -f suffix=abc123"
        in log
    )
    # Cleanup ran: nothing temporary remains; the image stays.
    s = harness.state
    assert (
        not (s / "identity").exists()
        and not (s / "fic").exists()
        and not (s / "role").exists()
    )
    assert not list(s.glob("secret-*"))
    assert (s / "pushed").read_text().strip() == tag
    assert "acr repository delete" not in log
    assert "CLEAN:" in result.stdout


def test_ids_go_to_gh_via_stdin_and_subscription_is_never_printed(harness):
    s = harness.state
    # Keep the secret files so we can read what gh received (skip cleanup's delete).
    result, log = _setup(harness)
    assert result.returncode == 0, result.stderr
    assert CLIENT not in log and TENANT not in log  # never on any argv
    out = result.stdout + result.stderr
    assert SUB not in out and CLIENT not in out and TENANT not in out
    assert "gh secret set AZURE_POC_BUILD_CLIENT_ID" in log
    assert "gh secret set AZURE_POC_TENANT_ID" in log
    assert "gh secret delete AZURE_POC_BUILD_CLIENT_ID" in log
    assert s.exists()


def test_secret_values_reach_gh_only_via_stdin(harness):
    # NO_RUN stops the flow after the secrets are set; cleanup then deletes them, so record
    # what gh received by keeping a copy from the fake.
    s = harness.state
    result, log = _setup(harness, NO_RUN="1")
    assert result.returncode == 1
    assert "couldn't find the dispatched workflow run" in result.stderr
    assert "gh secret set AZURE_POC_BUILD_CLIENT_ID" in log
    assert CLIENT not in log and TENANT not in log
    assert (s / "received-AZURE_POC_BUILD_CLIENT_ID").read_text() == CLIENT
    assert (s / "received-AZURE_POC_TENANT_ID").read_text() == TENANT
    assert not list(s.glob("secret-*"))  # cleanup ran on the error path


def _no_mutation(log):
    for verb in (
        "identity create",
        "identity delete",
        "federated-credential create",
        "federated-credential delete",
        "role assignment create",
        "role assignment delete",
        "secret set",
        "secret delete",
        "workflow run",
    ):
        assert verb not in log, verb


def test_existing_build_identity_refuses_without_touching_it(harness):
    s = harness.state
    (s / "identity").touch()  # left by an earlier run, or someone else's
    (s / "role").touch()
    (s / "fic").write_text("repo:someone/else:ref:refs/heads/main\n")
    result, log = _setup(harness)
    assert result.returncode == 1 and "already exists" in result.stderr
    assert "image-build-cleanup.sh abc123" in result.stderr
    _no_mutation(log)
    assert (s / "identity").exists() and (s / "role").exists() and (s / "fic").exists()


@pytest.mark.parametrize("name", ["AZURE_POC_BUILD_CLIENT_ID", "AZURE_POC_TENANT_ID"])
def test_existing_github_secret_refuses_before_any_azure_write(harness, name):
    s = harness.state
    (s / f"secret-{name}").write_text("pre-existing")
    result, log = _setup(harness)
    assert (
        result.returncode == 1
        and f"GitHub secret {name} already exists" in result.stderr
    )
    _no_mutation(log)
    assert (s / f"secret-{name}").read_text() == "pre-existing"  # untouched


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"GH_AUTH_EXIT": "1"}, "GitHub CLI isn't signed in"),
        ({"MAIN_SHA": "f" * 40}, "not the reviewed commit"),  # remote main moved
        ({"NO_WORKFLOW": "1"}, "isn't on main"),
        (
            {"ACTIVE_SUB": "99999999-8888-7777-6666-555555555555"},
            "active Azure subscription",
        ),
        ({"ACR_RG": "other-rg"}, "isn't in stm-poc-abc123-rg"),
        ({"ACR_ADMIN": "true"}, "admin user enabled"),
        ({"ACR_LOGIN": "evil.example.com"}, "unexpected login server"),
        ({"ACR_MODE": "AbacRepositoryPermissions"}, "role assignment mode"),
        ({"ACR_MODE": ""}, "role assignment mode is 'unknown'"),
        ({"OIDC_DEFAULT": "false"}, "customizes its OIDC subject claim"),
    ],
)
def test_preconditions_refuse_before_creating_anything(harness, extra, expected):
    result, log = _setup(harness, **extra)
    assert result.returncode == 1 and expected in result.stderr
    assert "identity create" not in log and "role assignment create" not in log
    assert "secret set" not in log and "workflow run" not in log
    assert "image-build-cleanup" not in result.stderr  # nothing to clean
    assert SUB not in result.stdout + result.stderr


def test_failed_workflow_exits_non_zero_and_still_cleans_up(harness):
    s = harness.state
    result, _ = _setup(harness, RUN_EXIT="1")
    assert result.returncode == 1 and "failed; no image is assumed" in result.stderr
    assert "STEP 5 DONE" not in result.stdout
    assert not (s / "identity").exists() and not list(s.glob("secret-*"))


def test_missing_tag_after_success_fails_and_cleans_up(harness):
    s = harness.state
    result, _ = _setup(harness, SKIP_PUSH="1")
    assert result.returncode == 1 and "isn't in stmpocabc123acr" in result.stderr
    assert not (s / "identity").exists()


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("abc123", SUB),
        ("ABC", SUB, SHA),
        ("abc123", "x", SHA),
        ("abc123", SUB, "de1b2b3"),
    ],
)
def test_setup_bad_arguments(harness, args):
    result, log = harness(SETUP, *args)
    assert result.returncode == 2 and log == ""


def test_cleanup_is_idempotent_and_keeps_images(harness):
    s = harness.state
    for f in ("identity", "role"):
        (s / f).touch()
    (s / "fic").write_text("x\n")
    (s / "secret-AZURE_POC_BUILD_CLIENT_ID").write_text(CLIENT)
    (s / "secret-AZURE_POC_TENANT_ID").write_text(TENANT)
    (s / "pushed").write_text("de1b2b3\n")
    first, log = harness(CLEANUP, "abc123", SUB)
    assert first.returncode == 0 and "CLEAN:" in first.stdout
    assert not any((s / f).exists() for f in ("identity", "fic", "role"))
    assert not list(s.glob("secret-*")) and (s / "pushed").exists()
    second, _ = harness(CLEANUP, "abc123", SUB)
    assert second.returncode == 0 and "CLEAN:" in second.stdout
    assert "acr repository delete" not in log


def test_cleanup_refuses_wrong_subscription(harness):
    (harness.state / "identity").touch()
    result, log = harness(
        CLEANUP, "abc123", SUB, ACTIVE_SUB="99999999-8888-7777-6666-555555555555"
    )
    assert result.returncode == 1 and "identity delete" not in log
    assert (harness.state / "identity").exists()


# ------------------------------------------------------------------- workflow (static)


@pytest.fixture(scope="module")
def wf():
    data = yaml.safe_load(WORKFLOW.read_text())
    data["on"] = data.pop(True, data.get("on"))  # YAML 1.1 parses `on:` as True
    return data


def test_workflow_is_manual_dispatch_only(wf):
    assert list(wf["on"]) == ["workflow_dispatch"]
    assert set(wf["on"]["workflow_dispatch"]["inputs"]) == {"commit", "suffix"}


def test_workflow_permissions_are_minimal(wf):
    assert wf["permissions"] == {"contents": "read", "id-token": "write"}
    assert all("permissions" not in job for job in wf["jobs"].values())


def test_workflow_runs_only_on_main_for_exact_head(wf):
    job = wf["jobs"]["build-push"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    first = job["steps"][0]["run"]
    assert '"$GITHUB_SHA" != "$COMMIT"' in first and "^[0-9a-f]{40}$" in first


def test_workflow_uses_oidc_without_secrets_or_subscription(wf):
    text = WORKFLOW.read_text()
    login = next(
        s
        for s in wf["jobs"]["build-push"]["steps"]
        if "azure/login" in s.get("uses", "")
    )
    assert set(login["with"]) == {"client-id", "tenant-id", "allow-no-subscriptions"}
    assert "client-secret" not in text and "creds:" not in text
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    assert "subscription" not in code.lower().replace("allow-no-subscriptions", "")


def test_workflow_actions_are_pinned_to_commits(wf):
    for step in wf["jobs"]["build-push"]["steps"]:
        if "uses" in step:
            ref = step["uses"].split("@", 1)[1]
            assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref), step[
                "uses"
            ]


def test_workflow_builds_from_archive_and_verifies(wf):
    runs = "\n".join(s.get("run", "") for s in wf["jobs"]["build-push"]["steps"])
    assert "git archive --format=tar HEAD backend" in runs
    assert "--platform linux/amd64" in runs and "${COMMIT:0:7}" in runs
    assert "docker manifest inspect" in runs
    assert "/oauth2/exchange" in runs and "--password-stdin" in runs
    checkout = next(
        s for s in wf["jobs"]["build-push"]["steps"] if "checkout" in s.get("uses", "")
    )
    assert checkout["with"]["persist-credentials"] is False


# --------------------------------------------- honest cleanup and status (review #85)


def test_cleanup_without_gh_is_incomplete_not_clean(harness):
    s = harness.state
    (s / "identity").touch()
    (s / "secret-AZURE_POC_TENANT_ID").write_text(TENANT)
    result, _ = harness(CLEANUP, "abc123", SUB, GH_AUTH_EXIT="1")
    assert result.returncode == 1
    assert "CLEAN:" not in result.stdout and "INCOMPLETE" in result.stderr
    assert "GitHub secrets" in result.stderr
    assert not (s / "identity").exists()  # the Azure part still ran
    assert (s / "secret-AZURE_POC_TENANT_ID").exists()


def test_cleanup_forbidden_lookup_is_not_treated_as_gone(harness):
    s = harness.state
    (s / "identity").touch()
    result, log = harness(CLEANUP, "abc123", SUB, ID_SHOW_FORBIDDEN="1")
    assert result.returncode == 1 and "INCOMPLETE" in result.stderr
    assert "CLEAN:" not in result.stdout
    assert "identity delete" not in log and (s / "identity").exists()


def test_setup_forbidden_identity_lookup_refuses_without_mutation(harness):
    result, log = _setup(harness, ID_SHOW_FORBIDDEN="1")
    assert result.returncode == 1 and "couldn't confirm whether" in result.stderr
    _no_mutation(log)


def test_cleanup_failure_after_successful_push_is_not_success(harness):
    s = harness.state
    result, _ = _setup(harness, GH_AUTH_FAIL_AFTER_DISPATCH="1")
    assert (s / "pushed").exists()  # the image itself made it
    assert result.returncode == 1
    assert "STEP 5 DONE" not in result.stdout
    assert "CLEANUP INCOMPLETE" in result.stderr and "STEP 5 NOT DONE" in result.stderr
    assert any(s.glob("secret-*"))  # really left behind, and reported as such


def test_cleanup_failure_keeps_an_earlier_failure_status(harness):
    result, _ = _setup(harness, RUN_EXIT="1", GH_AUTH_FAIL_AFTER_DISPATCH="1")
    assert result.returncode == 1
    assert "failed; no image is assumed" in result.stderr
    assert "CLEANUP INCOMPLETE" in result.stderr


# ------------------------------------------ local checkout must be the reviewed commit


def _assert_nothing_happened(log):
    _no_mutation(log)
    assert "az " not in log  # refused before reading any Azure metadata


@pytest.mark.parametrize(
    "change",
    [
        "modify-script",  # a tampered image-build.sh
        "untracked",  # e.g. a stray poc-prices file
        "staged",
    ],
)
def test_dirty_local_checkout_refuses_before_any_azure_or_github_write(harness, change):
    repo = harness.repo
    if change == "modify-script":
        script = repo / "infra" / "azure-poc" / "image-build.sh"
        script.write_text(script.read_text() + "\n# tampered\n")
    elif change == "untracked":
        (repo / "poc-prices-2026-12-07.json").write_text("{}")
    else:
        (repo / "new.txt").write_text("x")
        subprocess.run(["git", "-C", str(repo), "add", "new.txt"], check=True)
    result, log = _setup(harness)
    assert (
        result.returncode == 1 and "local changes or untracked files" in result.stderr
    )
    _assert_nothing_happened(log)


def test_local_checkout_at_another_commit_refuses(harness):
    other = "0" * 40
    result, log = harness(SETUP, "abc123", SUB, other, MAIN_SHA=other)
    assert result.returncode == 1 and "this checkout is at" in result.stderr
    _assert_nothing_happened(log)
