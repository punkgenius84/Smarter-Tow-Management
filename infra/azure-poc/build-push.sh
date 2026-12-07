#!/usr/bin/env bash
# Azure PoC runbook step 5 (workstation route): build the API image from an exact,
# reviewed commit on the operator's own machine and push it to the PoC registry.
# Owner-approved step. Used because `az acr build` (ACR Tasks) is refused on free-trial
# subscriptions (TasksOperationsNotAllowed) and Cloud Shell has no Docker daemon.
#
# Needs: git, Docker (running), Azure CLI signed in as the owner (`az login`). Works in
# bash on Linux/macOS, WSL, or Git Bash on Windows. Usage, from the repository root:
#     bash infra/azure-poc/build-push.sh <suffix> <subscription-id> <full-commit-sha>
#
# Safety: refuses unless HEAD is exactly <full-commit-sha> with no modified tracked files
# and no untracked files under backend/; refuses if the active Azure subscription differs,
# the registry has its admin user enabled, or its role assignment mode isn't
# LegacyRegistryPermissions (where the subscription Owner has push). The build context is `git archive HEAD
# backend` (committed files only). Login uses the operator's Entra identity via
# `az acr login` (no registry password); the script logs Docker out of the registry and
# removes the build context on every exit. It creates no Azure resources, identities,
# role assignments or secrets; it only pushes one image tag.
set -euo pipefail

suffix="${1:-}"
subscription="${2:-}"
expected="${3:-}"
usage() {
  echo "usage: build-push.sh <suffix> <subscription-id> <full-commit-sha>" >&2
  exit 2
}
uuid='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
subscription="${subscription,,}"
expected="${expected,,}"
[[ "$suffix" =~ ^[a-z0-9]{3,8}$ ]] || usage
[[ "$subscription" =~ $uuid && "$subscription" != 00000000-0000-0000-0000-000000000000 ]] || usage
[[ "$expected" =~ ^[0-9a-f]{40}$ ]] || usage

[[ -f backend/Dockerfile ]] || { echo "REFUSED: run from the repository root." >&2; exit 2; }
azv() { az "$@" | tr -d '\r'; } # Windows az can emit CRLF; pipefail keeps az's exit status

head=$(git rev-parse HEAD)
if [[ "$head" != "$expected" ]]; then
  echo "REFUSED: HEAD is ${head}, not the reviewed commit ${expected}." >&2
  exit 1
fi
if [[ -n "$(git status --porcelain --untracked-files=no)" ]] ||
  [[ -n "$(git ls-files --others --exclude-standard -- backend)" ]]; then
  echo "REFUSED: modified tracked files or untracked files under backend/." >&2
  exit 1
fi
tag="${head:0:7}"

active=$(azv account show --query id -o tsv)
if [[ "${active,,}" != "$subscription" ]]; then
  echo "REFUSED: active Azure subscription ${active:-none} isn't ${subscription}." >&2
  exit 1
fi

acr="stmpoc${suffix}acr"
rg="stm-poc-${suffix}-rg"
acr_info=$(azv acr show --subscription "$subscription" --name "$acr" \
  --query "[resourceGroup, adminUserEnabled, loginServer, roleAssignmentMode]" -o tsv |
  tr '\n\t' '  ')
read -r acr_rg admin login mode <<< "$acr_info"
if [[ "${acr_rg,,}" != "$rg" ]]; then
  echo "REFUSED: registry ${acr} isn't in ${rg} (found ${acr_rg:-none})." >&2
  exit 1
fi
if [[ "$admin" != "false" ]]; then
  echo "REFUSED: registry ${acr} has its admin user enabled; expected disabled." >&2
  exit 1
fi
[[ "$login" == "${acr}.azurecr.io" ]] || { echo "REFUSED: unexpected login server ${login}." >&2; exit 1; }
# Owner's push permission holds only in "RBAC Registry Permissions" mode. In ABAC mode
# (AbacRepositoryPermissions) Owner grants no data-plane access, and this script never
# changes role assignments. A missing value (for example an old Azure CLI) also refuses.
if [[ "${mode:-}" != "LegacyRegistryPermissions" ]]; then
  echo "REFUSED: registry ${acr} role assignment mode is '${mode:-unknown}', not" \
    "LegacyRegistryPermissions (RBAC Registry Permissions). Update Azure CLI (az upgrade) or" \
    "check the registry's Properties in the portal; don't change role assignments here." >&2
  exit 1
fi

docker info >/dev/null 2>&1 || { echo "REFUSED: Docker isn't running." >&2; exit 1; }

ctx=""
logged_in=""
cleanup() {
  [[ -n "$ctx" ]] && rm -rf "$ctx"
  if [[ -n "$logged_in" ]]; then docker logout "$login" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

ctx=$(mktemp -d)
git archive --format=tar HEAD backend | tar -x -C "$ctx"
image="${login}/stm-api:${tag}"

echo "Building ${image} from ${head} (committed files only)..."
docker build --pull --platform linux/amd64 -t "$image" "$ctx/backend"

echo "Signing in to ${acr} with your Entra identity..."
az acr login --subscription "$subscription" --name "$acr"
logged_in=1

echo "Pushing ${image}..."
docker push "$image"

tags=$(azv acr repository show-tags --subscription "$subscription" --name "$acr" \
  --repository stm-api -o tsv)
if ! grep -qx "$tag" <<< "$tags"; then
  echo "FAILED: ${tag} isn't listed in ${acr}/stm-api after the push." >&2
  exit 1
fi
echo "STEP 5 DONE: ${image} is in ${acr}. Use --image-tag ${tag} for the Phase 2 preflight."
