#!/usr/bin/env bash
# Remove everything image-build.sh created for the one-time GitHub Actions push, and keep
# the pushed image. Idempotent: safe to run again, or on its own after a dropped shell.
#     bash infra/azure-poc/image-build-cleanup.sh <suffix> <subscription-id>
# Removes: the AcrPush role assignment(s) of stm-poc-<suffix>-build-id on the registry, the
# identity itself (which deletes its federated credential), and the GitHub secrets
# AZURE_POC_BUILD_CLIENT_ID / AZURE_POC_TENANT_ID. Prints CLEAN only when all of that is
# confirmed; otherwise prints INCOMPLETE with the reasons and exits non-zero (an Azure
# lookup that fails for any reason other than ResourceNotFound is never treated as gone).
# Never deletes images or other resources, and never prints the subscription ID.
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
acr_push_role="8311e382-0749-4cb8-b61a-304f252e45ec"
azv() { az "$@" | tr -d '\r'; }

active=$(azv account show --query id -o tsv)
if [[ "${active,,}" != "$subscription" ]]; then
  echo "REFUSED: the active Azure subscription isn't the one given (run az account set)." >&2
  exit 1
fi

incomplete=()

# present | absent | error: only a confirmed ResourceNotFound counts as absent.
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

case "$(identity_state)" in
  present)
    principal=$(azv identity show --subscription "$subscription" -g "$rg" -n "$identity" \
      --query principalId -o tsv)
    acr_id=$(azv acr show --subscription "$subscription" --name "$acr" --query id -o tsv)
    ids=$(azv role assignment list --subscription "$subscription" --scope "$acr_id" \
      --assignee "$principal" --role "$acr_push_role" --query "[].id" -o tsv)
    if [[ -n "$ids" ]]; then
      # shellcheck disable=SC2086 # one ID per word
      az role assignment delete --subscription "$subscription" --ids $ids -o none
    fi
    # Deleting the identity also deletes its federated credentials.
    az identity delete --subscription "$subscription" -g "$rg" -n "$identity" -o none
    ;;
  absent) ;;
  *) incomplete+=("couldn't confirm whether ${identity} exists (authorization or network error)") ;;
esac

if gh auth status >/dev/null 2>&1 &&
  existing=$(gh secret list --repo "$repo_slug" --json name --jq '.[].name'); then
  for name in AZURE_POC_BUILD_CLIENT_ID AZURE_POC_TENANT_ID; do
    if grep -qx "$name" <<< "$existing"; then
      gh secret delete "$name" --repo "$repo_slug" ||
        incomplete+=("couldn't delete GitHub secret ${name}")
    fi
  done
else
  incomplete+=("couldn't check or delete the GitHub secrets (sign in with gh auth login)")
fi

case "$(identity_state)" in
  absent) ;;
  present) incomplete+=("${identity} still exists") ;;
  *) incomplete+=("couldn't confirm ${identity} is gone") ;;
esac

if ((${#incomplete[@]})); then
  echo "INCOMPLETE: temporary build credentials may remain:" >&2
  printf '  - %s\n' "${incomplete[@]}" >&2
  exit 1
fi
echo "CLEAN: build identity (and its federated credential), AcrPush role assignment and GitHub secrets removed; images kept."
