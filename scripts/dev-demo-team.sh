#!/usr/bin/env bash
# Add a made-up dispatcher, billing clerk and driver to the demo company, so each role can be
# tested by signing in as it. Run after dev-new-company.sh. Prompts for one shared password.
# Development only: app.demo_team refuses unless APP_ENV is development or test.
set -euo pipefail
# shellcheck source=scripts/dev-env.sh
source "$(dirname "$0")/dev-env.sh"
cd "$REPO_ROOT/backend"

COMPANY_SLUG="${STM_DEMO_COMPANY_SLUG:-demo-towing}"
OWNER_EMAIL="${STM_DEMO_OWNER_EMAIL:-owner@example.com}"

python -m app.demo_team --company "$COMPANY_SLUG" --as "$OWNER_EMAIL"
echo
echo "Sign in at $WEB_ORIGIN as any of them (use a private window to stay signed in as the owner)."
