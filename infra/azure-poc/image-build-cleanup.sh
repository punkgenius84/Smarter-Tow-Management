#!/usr/bin/env bash
# Remove everything image-build.sh created for the one-time GitHub Actions push, and keep
# the pushed image. Idempotent: safe to run again, or on its own after a dropped shell.
#     bash infra/azure-poc/image-build-cleanup.sh <suffix> <subscription-id>
# Removes: the AcrPush role assignment(s) of stm-poc-<suffix>-build-id on the registry, its
# federated credential, the identity itself, and the GitHub secrets
# AZURE_POC_BUILD_CLIENT_ID / AZURE_POC_TENANT_ID. Never deletes images or other
# resources, and never prints the subscription ID.
set -euo pipefail

suffix="${1:-}"
subscription="${2:-}"
uuid='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
subscription="${subscription,,}"
if [[ ! "$suffix" =~ ^[a-z0-9]{3,8}$ ]] || [[ ! "$subscription" =~ $uuid ]] ||
  [[ "$subscription" == 00000000-0000-0000-0000-000000000000 ]]; then
  echo "usage: image-build-cleanup.sh <suffix> <subscription-id>" >&2
  exit 2
fi
repo_slug="punkgenius84/Smarter-Tow-Management"
rg="stm-poc-${suffix}-rg"
acr="stmpoc${suffix}acr"
identity="stm-poc-${suffix}-build-id"
fic="github-main"
acr_push_role="8311e382-0749-4cb8-b61a-304f252e45ec"
azv() { az "$@" | tr -d '\r'; }

active=$(azv account show --query id -o tsv)
if [[ "${active,,}" != "$subscription" ]]; then
  echo "REFUSED: the active Azure subscription isn't the one given (run az account set)." >&2
  exit 1
fi

principal=$(azv identity show --subscription "$subscription" -g "$rg" -n "$identity" \
  --query principalId -o tsv 2>/dev/null || true)
if [[ -n "$principal" ]]; then
  acr_id=$(azv acr show --subscription "$subscription" --name "$acr" --query id -o tsv)
  ids=$(azv role assignment list --subscription "$subscription" --scope "$acr_id" \
    --assignee "$principal" --role "$acr_push_role" --query "[].id" -o tsv)
  if [[ -n "$ids" ]]; then
    # shellcheck disable=SC2086 # one ID per word
    az role assignment delete --subscription "$subscription" --ids $ids -o none
  fi
  if azv identity federated-credential show --subscription "$subscription" -g "$rg" \
    --identity-name "$identity" -n "$fic" -o none 2>/dev/null; then
    az identity federated-credential delete --subscription "$subscription" -g "$rg" \
      --identity-name "$identity" -n "$fic" --yes -o none
  fi
  az identity delete --subscription "$subscription" -g "$rg" -n "$identity" -o none
fi

if gh auth status >/dev/null 2>&1; then
  existing=$(gh secret list --repo "$repo_slug" --json name --jq '.[].name')
  for name in AZURE_POC_BUILD_CLIENT_ID AZURE_POC_TENANT_ID; do
    if grep -qx "$name" <<< "$existing"; then
      gh secret delete "$name" --repo "$repo_slug"
    fi
  done
else
  echo "WARNING: gh isn't signed in; delete the AZURE_POC_* secrets in the repo settings." >&2
fi

if azv identity show --subscription "$subscription" -g "$rg" -n "$identity" -o none 2>/dev/null; then
  echo "NOT CLEAN: ${identity} still exists." >&2
  exit 1
fi
echo "CLEAN: build identity, federated credential, role assignment and GitHub secrets removed; images kept."
