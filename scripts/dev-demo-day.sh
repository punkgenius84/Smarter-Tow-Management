#!/usr/bin/env bash
# Development only: fill the demo company with a made-up day of calls in every state
# (new, quoted, on hold, on the road, finished and invoiced, partly paid, paid, a motor-club
# account, cancelled, unable to service, a paper run-sheet call and an impounded vehicle).
# Needs a published rate schedule: set your approval PIN and publish the demo schedule in
# the app first. It refuses if the company already has calls.
set -euo pipefail
source "$(dirname "$0")/dev-env.sh"
cd "$REPO_ROOT/backend"

COMPANY_SLUG="${STM_DEMO_COMPANY_SLUG:-demo-towing}"
OWNER_EMAIL="${STM_DEMO_OWNER_EMAIL:-owner@example.com}"

python -m app.demo_day --company "$COMPANY_SLUG" --as "$OWNER_EMAIL"
echo
echo "Reload the app at $WEB_ORIGIN to see them."
