#!/usr/bin/env bash
# Create a synthetic test company and its owner on an empty development database, then add
# demo data (trucks, the owner's driver profile, sample customers, a draft rate schedule).
# Prompts for the owner's password. Development only.
set -euo pipefail
# shellcheck source=scripts/dev-env.sh
source "$(dirname "$0")/dev-env.sh"
cd "$REPO_ROOT/backend"

COMPANY_NAME="${STM_DEMO_COMPANY_NAME:-Demo Towing}"
COMPANY_SLUG="${STM_DEMO_COMPANY_SLUG:-demo-towing}"
OWNER_EMAIL="${STM_DEMO_OWNER_EMAIL:-owner@example.com}"
OWNER_NAME="${STM_DEMO_OWNER_NAME:-Demo Owner}"

python -m app.bootstrap --company-name "$COMPANY_NAME" --company-slug "$COMPANY_SLUG" \
  --owner-email "$OWNER_EMAIL" --owner-name "$OWNER_NAME"
python -m app.demo_seed --company "$COMPANY_SLUG" --as "$OWNER_EMAIL"
echo
echo "Sign in at $WEB_ORIGIN as $OWNER_EMAIL with the password you just chose."
