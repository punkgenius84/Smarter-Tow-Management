#!/usr/bin/env bash
# Azure PoC create step (runbook step 3 / step 6). Owner-approved step; run it only after
# a passing preflight for the same phase, suffix, deployment name and image tag.
#
# Usage, from the repository root in Cloud Shell:
#     bash infra/azure-poc/deploy.sh 1 <suffix> <subscription-id>
#     bash infra/azure-poc/deploy.sh 2 <suffix> <subscription-id> <image-tag>
#
# The subscription is the one the preflight checked. It is passed explicitly to every az
# call, and the script refuses if the active Azure CLI subscription differs.
#
# The PostgreSQL admin password is the EXISTING one set at Phase 1, prompted for without
# echo into an unexported shell variable (any inherited STM_POC_PG_ADMIN_PASSWORD is unset
# first). It is JSON-encoded through stdin into a 0600 temp parameters file, never an
# argument or a child's environment. The script exits non-zero if the deployment fails,
# and the temp file is removed and the password unset on every exit.
set -euo pipefail
unset STM_POC_PG_ADMIN_PASSWORD

phase="${1:-}"
suffix="${2:-}"
subscription="${3:-}"
tag="${4:-}"
usage() {
  echo "usage: deploy.sh 1 <suffix> <subscription-id> | deploy.sh 2 <suffix> <subscription-id> <image-tag>" >&2
  exit 2
}
uuid='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
[[ "$phase" == 1 || "$phase" == 2 ]] || usage
[[ "$suffix" =~ ^[a-z0-9]{3,8}$ ]] || usage
subscription="${subscription,,}"
[[ "$subscription" =~ $uuid && "$subscription" != 00000000-0000-0000-0000-000000000000 ]] || usage
if [[ "$phase" == 2 ]]; then
  [[ "$tag" =~ ^[0-9a-f]{7,40}$ ]] || usage
  apps=(deployApps=true "imageTag=${tag}")
else
  [[ -z "$tag" ]] || usage
  apps=(deployApps=false)
fi
for f in infra/azure-poc/main.bicep infra/azure-poc/poc.parameters.json; do
  [[ -f "$f" ]] || { echo "REFUSED: run from the repository root ($f missing)." >&2; exit 2; }
done
name="stm-poc-phase${phase}-centralus-${suffix}"

active=$(az account show --query id -o tsv)
if [[ "${active,,}" != "$subscription" ]]; then
  echo "REFUSED: active Azure subscription ${active:-none} isn't ${subscription}; run" \
    "'az account set --subscription ${subscription}' and re-check the preflight." >&2
  exit 1
fi

tmp=""
cleanup() {
  [[ -n "$tmp" ]] && rm -f "$tmp"
  unset admin_pw
}
trap cleanup EXIT

admin_pw=""
read -rs -p "Existing PostgreSQL admin password: " admin_pw || true
echo
if [[ -z "$admin_pw" ]]; then
  echo "REFUSED: empty PostgreSQL admin password; nothing was deployed." >&2
  exit 1
fi

umask 077
tmp=$(mktemp)
# JSON-encode via stdin so quotes or backslashes in the password can't break the file.
printf '%s' "$admin_pw" | python3 -c '
import json, sys
value = sys.stdin.read()
with open(sys.argv[1], "w") as handle:
    json.dump({"parameters": {"postgresAdminPassword": {"value": value}}}, handle)
' "$tmp"
unset admin_pw


echo "Creating deployment ${name} (phase ${phase}) in centralus..."
az deployment sub create --subscription "$subscription" --location centralus \
  --name "$name" --template-file infra/azure-poc/main.bicep \
  --parameters @infra/azure-poc/poc.parameters.json --parameters @"$tmp" \
  --parameters "${apps[@]}"
echo "Deployment ${name} succeeded."
