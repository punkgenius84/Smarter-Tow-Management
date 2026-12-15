#!/usr/bin/env bash
# First start only: on an empty development database, create the synthetic demo company,
# its owner, demo data and the demo team (dispatcher, billing, driver), all with one random
# password. The logins go to backend/.dev-logins.txt (git-ignored, readable only by you)
# and are printed by dev-up.sh. Does nothing once any company exists. Development only.
set -euo pipefail
# shellcheck source=scripts/dev-env.sh
source "$(dirname "$0")/dev-env.sh"
cd "$REPO_ROOT/backend"

LOGINS="$REPO_ROOT/backend/.dev-logins.txt"
SLUG="${STM_DEMO_COMPANY_SLUG:-demo-towing}"
OWNER_EMAIL="${STM_DEMO_OWNER_EMAIL:-owner@example.com}"

companies="$(python - <<'PY'
import os
import psycopg
with psycopg.connect(os.environ["STM_DB_ADMIN_URL"].replace("+psycopg", "")) as conn:
    print(conn.execute("SELECT count(*) FROM companies").fetchone()[0])
PY
)"
if [[ "$companies" != "0" ]]; then
  exit 0
fi

echo "First start: creating the made-up demo company and its staff..."
PASSWORD="$(python -c 'import secrets; print("demo-" + secrets.token_urlsafe(9))')"
printf '%s\n' "$PASSWORD" | python -m app.bootstrap --company-name "Demo Towing" \
  --company-slug "$SLUG" --owner-email "$OWNER_EMAIL" --owner-name "Demo Owner" \
  --password-stdin --yes
python -m app.demo_seed --company "$SLUG" --as "$OWNER_EMAIL"
printf '%s\n' "$PASSWORD" | python -m app.demo_team --company "$SLUG" --as "$OWNER_EMAIL" \
  --password-stdin

umask 077
cat >"$LOGINS" <<TXT
Test logins for this codespace only (made-up accounts, made-up data).
Password for all four: $PASSWORD

  $OWNER_EMAIL       (owner: everything)
  dispatcher@example.com  (dispatcher)
  billing@example.com     (billing)
  driver@example.com      (driver)
TXT
