#!/usr/bin/env bash
# Azure PoC runbook step 5 (default route): build the API image in GitHub Actions and push
# it to the PoC registry, with no software installed on the owner's computer.
# Owner-approved step, run in Azure Cloud Shell (which has az and gh):
#     bash infra/azure-poc/image-build.sh <suffix> <subscription-id> <full-commit-sha>
#
# What it creates, all temporary and inside the PoC resource group or registry scope:
#   1. user-assigned identity stm-poc-<suffix>-build-id (tagged stm-poc=true), separate
#      from the app's runtime identity;
#   2. one federated credential on it trusting only GitHub OIDC tokens for this repo's
#      main branch, using GitHub's immutable subject format (repo:<owner>@<owner-id>/
#      <repo>@<repo-id>:ref:refs/heads/main, read live from the GitHub API) because the
#      repository was created after GitHub's 2026-07-15 rollout (no secret or password);
#   3. one AcrPush role assignment for it, scoped to the PoC registry only;
#   4. GitHub Actions secrets AZURE_POC_BUILD_CLIENT_ID and AZURE_POC_TENANT_ID, set from
#      stdin (never printed).
# It then dispatches .github/workflows/azure-poc-image.yml on main for the exact commit,
# waits for it, verifies the tag in the registry, and runs image-build-cleanup.sh, which
# removes 1-4 and keeps the image. If the shell drops, run the cleanup script yourself.
#
# Refuses before creating anything unless: args are valid; this local checkout (including
# this script) is exactly <full-commit-sha> with no changes or untracked files; gh is signed in; main's HEAD is
# exactly <full-commit-sha> and contains the workflow; the active subscription matches;
# the registry is stmpoc<suffix>acr in stm-poc-<suffix>-rg with admin disabled and
# role assignment mode LegacyRegistryPermissions (AcrPush is honoured only there; this
# script never changes the registry's mode); the repo uses GitHub's default OIDC subject
# (no custom claim template); and neither the build identity nor the two GitHub secrets
# already exist (they are reserved for this run; run image-build-cleanup.sh first if a
# previous run left them). The subscription ID is never printed.
# No subscription, offer or spending-limit setting is touched.
set -euo pipefail

suffix="${1:-}"
subscription="${2:-}"
expected="${3:-}"
usage() {
  echo "usage: image-build.sh <suffix> <subscription-id> <full-commit-sha>" >&2
  exit 2
}
uuid='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
subscription="${subscription,,}"
expected="${expected,,}"
[[ "$suffix" =~ ^[a-z0-9]{3,8}$ ]] || usage
[[ "$subscription" =~ $uuid && "$subscription" != 00000000-0000-0000-0000-000000000000 ]] || usage
[[ "$expected" =~ ^[0-9a-f]{40}$ ]] || usage

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_slug="punkgenius84/Smarter-Tow-Management"
workflow="azure-poc-image.yml"
rg="stm-poc-${suffix}-rg"
acr="stmpoc${suffix}acr"
identity="stm-poc-${suffix}-build-id"
fic="github-main"
acr_push_role="8311e382-0749-4cb8-b61a-304f252e45ec" # built-in AcrPush
tag="${expected:0:7}"
azv() { az "$@" | tr -d '\r'; }
refuse() { echo "REFUSED: $*" >&2; exit 1; }
# present | absent | error: only a confirmed ResourceNotFound counts as absent, so an
# authorization or network failure is never mistaken for "doesn't exist".
identity_state() {
  local err
  if err=$(az identity show --subscription "$subscription" -g "$rg" -n "$identity" -o none 2>&1); then
    echo present
  elif grep -q "ResourceNotFound" <<< "$err"; then
    echo absent
  else
    echo error
  fi
}

# --- read-only checks; nothing is created until all pass ---------------------------
# This script performs the Azure setup, so it must itself be the unmodified tracked
# version at the reviewed commit: the local checkout is exactly <full-commit-sha> and clean
# (no modified, staged or untracked files).
root="$(cd "${here}/../.." && pwd)"
local_head=$(git -C "$root" rev-parse HEAD 2>/dev/null || true)
[[ "$local_head" == "$expected" ]] ||
  refuse "this checkout is at ${local_head:-unknown}, not ${expected}; check out that commit."
dirty=$(git -C "$root" status --porcelain 2>&1) || refuse "couldn't read this checkout's status."
[[ -z "$dirty" ]] ||
  refuse "this checkout has local changes or untracked files; use a clean clone of ${expected}" \
    "(move files like poc-prices-*.json out of the repo)."
gh auth status >/dev/null 2>&1 || refuse "GitHub CLI isn't signed in (gh auth login)."
repo_info=$(gh api "repos/${repo_slug}" --jq '"\(.full_name) \(.owner.login) \(.owner.id) \(.name) \(.id)"')
read -r full_name owner_login owner_id repo_name repo_id <<< "$repo_info"
[[ "${full_name,,}" == "${repo_slug,,}" ]] || refuse "unexpected repository ${full_name}."
[[ "$owner_id" =~ ^[0-9]+$ && "$repo_id" =~ ^[0-9]+$ ]] || refuse "couldn't read the repository IDs."
oidc_default=$(gh api "repos/${full_name}/actions/oidc/customization/sub" --jq .use_default)
[[ "$oidc_default" == "true" ]] ||
  refuse "this repo customizes its OIDC subject claim; the federated credential would not match."
main_sha=$(gh api "repos/${full_name}/commits/main" --jq .sha)
[[ "$main_sha" == "$expected" ]] ||
  refuse "main is at ${main_sha}, not the reviewed commit ${expected}."
gh api "repos/${full_name}/contents/.github/workflows/${workflow}?ref=${expected}" \
  --jq .name >/dev/null || refuse "workflow ${workflow} isn't on main at ${expected}."

active=$(azv account show --query id -o tsv)
[[ "${active,,}" == "$subscription" ]] ||
  refuse "the active Azure subscription isn't the one given (run az account set)."

acr_info=$(azv acr show --subscription "$subscription" --name "$acr" \
  --query "[id, resourceGroup, adminUserEnabled, loginServer, roleAssignmentMode]" -o tsv |
  tr '\n\t' '  ')
read -r acr_id acr_rg admin login mode <<< "$acr_info"
[[ "${acr_rg,,}" == "$rg" ]] || refuse "registry ${acr} isn't in ${rg}."
[[ "$admin" == "false" ]] || refuse "registry ${acr} has its admin user enabled."
[[ "$login" == "${acr}.azurecr.io" ]] || refuse "unexpected login server ${login}."
[[ "${mode:-}" == "LegacyRegistryPermissions" ]] ||
  refuse "registry role assignment mode is '${mode:-unknown}'; AcrPush needs" \
    "LegacyRegistryPermissions. Stop: the ABAC route needs a separate owner decision."

# GitHub's immutable subject format (repositories created after 2026-07-15).
subject="repo:${owner_login}@${owner_id}/${repo_name}@${repo_id}:ref:refs/heads/main"

# Reserved names must not exist yet: this run owns everything it later cleans up.
case "$(identity_state)" in
  absent) ;;
  present)
    refuse "${identity} already exists (an earlier run?). Re-authenticate az and gh, run" \
      "image-build-cleanup.sh ${suffix} <subscription-id>, confirm it prints CLEAN, then retry." ;;
  *) refuse "couldn't confirm whether ${identity} exists (authorization or network error)." ;;
esac
existing_secrets=$(gh secret list --repo "$full_name" --json name --jq '.[].name')
for name in AZURE_POC_BUILD_CLIENT_ID AZURE_POC_TENANT_ID; do
  if grep -qx "$name" <<< "$existing_secrets"; then
    refuse "GitHub secret ${name} already exists; it's reserved for this run. Run" \
      "image-build-cleanup.sh first (or remove it), then retry."
  fi
done

# --- from here on, always clean up on exit (also if the run is interrupted) ---------
created=""
verified=""
finish() {
  status=$?
  if [[ -n "$created" ]]; then
    echo "Cleaning up the temporary build identity, role assignment and secrets..."
    if ! bash "${here}/image-build-cleanup.sh" "$suffix" "$subscription"; then
      echo "" >&2
      echo "!!! CLEANUP INCOMPLETE: temporary build credentials may remain (identity" \
        "${identity}, its AcrPush role, GitHub secrets). Re-authenticate az and gh and run:" >&2
      echo "!!!   bash infra/azure-poc/image-build-cleanup.sh ${suffix} <subscription-id>" >&2
      echo "!!! until it prints CLEAN." >&2
      [[ "$status" == 0 ]] && status=1 # a cleanup failure never reports success
    fi
  fi
  if [[ "$status" == 0 && -n "$verified" ]]; then
    echo "STEP 5 DONE: stm-api:${tag} is in ${acr}; temporary credentials removed." \
      "Use --image-tag ${tag} for the Phase 2 preflight."
  else
    echo "STEP 5 NOT DONE (exit ${status})." >&2
  fi
  exit "$status"
}
trap finish EXIT

echo "Creating temporary build identity ${identity} in ${rg}..."
created=1
az identity create --subscription "$subscription" -g "$rg" -n "$identity" \
  --location centralus --tags stm-poc=true data=synthetic-only purpose=image-build -o none
id_info=$(azv identity show --subscription "$subscription" -g "$rg" -n "$identity" \
  --query "[principalId, clientId, tenantId]" -o tsv | tr '\n\t' '  ')
read -r principal client tenant <<< "$id_info"
[[ "$principal" =~ $uuid && "$client" =~ $uuid && "$tenant" =~ $uuid ]] ||
  refuse "couldn't read the build identity's IDs."

az identity federated-credential create --subscription "$subscription" -g "$rg" \
  --identity-name "$identity" -n "$fic" \
  --issuer https://token.actions.githubusercontent.com \
  --subject "$subject" --audiences api://AzureADTokenExchange -o none

assigned=$(azv role assignment list --subscription "$subscription" --scope "$acr_id" \
  --assignee "$principal" --role "$acr_push_role" --query "length(@)" -o tsv)
if [[ "$assigned" == "0" ]]; then
  az role assignment create --subscription "$subscription" --scope "$acr_id" \
    --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
    --role "$acr_push_role" -o none
fi

printf '%s' "$client" | gh secret set AZURE_POC_BUILD_CLIENT_ID --repo "$full_name"
printf '%s' "$tenant" | gh secret set AZURE_POC_TENANT_ID --repo "$full_name"
unset client tenant

# --- dispatch the exact commit and wait ---------------------------------------------
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
gh workflow run "$workflow" --repo "$full_name" --ref main \
  -f "commit=${expected}" -f "suffix=${suffix}"
run=""
for _ in $(seq 1 24); do
  run=$(gh run list --repo "$full_name" --workflow "$workflow" --branch main \
    --event workflow_dispatch --limit 10 --json databaseId,headSha,createdAt,url \
    --jq "[.[] | select(.headSha == \"${expected}\" and .createdAt >= \"${since}\")][0]
          | select(. != null) | \"\(.databaseId) \(.url)\"")
  [[ -n "$run" ]] && break
  sleep 5
done
[[ -n "$run" ]] || refuse "couldn't find the dispatched workflow run."
read -r run_id run_url <<< "$run"
echo "Workflow run: ${run_url}"
gh run watch "$run_id" --repo "$full_name" --exit-status --interval 15 ||
  refuse "workflow run ${run_url} failed; no image is assumed."

tags=$(azv acr repository show-tags --subscription "$subscription" --name "$acr" \
  --repository stm-api -o tsv)
grep -qx "$tag" <<< "$tags" || refuse "stm-api:${tag} isn't in ${acr} after the run."
echo "Verified stm-api:${tag} in ${acr}."
verified=1
