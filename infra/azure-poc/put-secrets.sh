#!/usr/bin/env bash
# Azure PoC runbook step 4: write the Phase 2 secrets to Key Vault. Owner-approved step.
#
# Usage, from the repository root in Cloud Shell:
#     bash infra/azure-poc/put-secrets.sh <suffix>
#
# The PostgreSQL admin password is the EXISTING one set at Phase 1. It is prompted for
# without echo and kept in an unexported shell variable, so no child process (python3,
# az) sees it in its environment or arguments. Any inherited STM_POC_PG_ADMIN_PASSWORD
# is removed from the environment first. It is never invented, reused, or written
# outside a 0600 temp file.
# Every other value is generated here. Any failure stops the script with a non-zero exit;
# the temp file is removed and the sensitive variables are unset on every exit.
set -euo pipefail
unset STM_POC_PG_ADMIN_PASSWORD  # never pass the password to children via the environment

suffix="${1:-}"
if [[ ! "$suffix" =~ ^[a-z0-9]{3,8}$ ]]; then
  echo "usage: put-secrets.sh <suffix>   (3-8 lowercase letters or digits)" >&2
  exit 2
fi
kv="stmpoc${suffix}kv"

tmp=""
cleanup() {
  [[ -n "$tmp" ]] && rm -f "$tmp"
  unset admin_pw admin_enc app_pw mig_pw
}
trap cleanup EXIT

admin_pw=""
read -rs -p "Existing PostgreSQL admin password: " admin_pw || true
echo
if [[ -z "$admin_pw" ]]; then
  echo "REFUSED: empty PostgreSQL admin password; nothing was written." >&2
  exit 1
fi

pg=$(az deployment sub show --name "stm-poc-phase1-centralus-${suffix}" \
  --query properties.outputs.postgresHost.value -o tsv)
if [[ -z "$pg" ]]; then
  echo "REFUSED: couldn't read postgresHost from the Phase 1 deployment." >&2
  exit 1
fi

umask 077
tmp=$(mktemp)

put() { # name value: the value goes through the 0600 temp file, never argv
  printf '%s' "$2" > "$tmp"
  az keyvault secret set --vault-name "$kv" --name "$1" --file "$tmp" -o none
  : > "$tmp"
}
gen() { python3 -c 'import secrets; print(secrets.token_urlsafe(48))'; }
enc() { # URL-encode stdin (keeps the password off every command line)
  python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.stdin.read(), safe=""))'
}

app_pw=$(gen)
mig_pw=$(gen)
admin_enc=$(printf '%s' "$admin_pw" | enc)

put app-password "$app_pw"
put migrator-password "$mig_pw"
put db-admin-url "postgresql+psycopg://stmadmin:${admin_enc}@${pg}:5432/smarter_tow?sslmode=require"
put migration-database-url "postgresql+psycopg://stm_migrator:${mig_pw}@${pg}:5432/smarter_tow?sslmode=require"
put database-url "postgresql+psycopg://stm_app:${app_pw}@${pg}:5432/smarter_tow?sslmode=require"
put auth-rate-limit-key "$(gen)"
put auth-csrf-key "$(gen)"
put auth-mfa-key "$(gen)"
unset admin_enc

echo "Wrote 8 secrets to ${kv}. Values were not printed."
