#!/usr/bin/env bash
# One step start for Codespaces: the dev container runs this each time you open the
# codespace. It prepares the database, creates the demo company and logins the first
# time (scripts/dev-first-run.sh), then runs the API and the web app in this terminal.
# If the app is already running (a second window), it only shows the logins again.
set -euo pipefail
# shellcheck source=scripts/dev-env.sh
source "$(dirname "$0")/dev-env.sh"

if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready', timeout=2)" 2>/dev/null; then
  echo "The app is already running in another terminal. Web app: $WEB_ORIGIN"
  if [[ -f "$REPO_ROOT/backend/.dev-logins.txt" ]]; then
    cat "$REPO_ROOT/backend/.dev-logins.txt"
  fi
  exit 0
fi
exec bash "$REPO_ROOT/scripts/dev-up.sh" --with-demo
