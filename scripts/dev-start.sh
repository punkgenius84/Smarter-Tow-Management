#!/usr/bin/env bash
# One step start for Codespaces: the dev container runs this each time you open the
# codespace. It prepares the database, creates the demo company and logins the first
# time (scripts/dev-first-run.sh), then runs the API and the web app in this terminal.
# If the app is already running (a second window), it only shows the logins again.
# If an earlier start was cut off and left the API running without the web app, it
# starts the web app on its own.
set -euo pipefail
# shellcheck source=scripts/dev-env.sh
source "$(dirname "$0")/dev-env.sh"

answers() {
  python -c "import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=2)" "$1" 2>/dev/null
}
show_logins() {
  if [[ -f "$REPO_ROOT/backend/.dev-logins.txt" ]]; then
    cat "$REPO_ROOT/backend/.dev-logins.txt"
  fi
}

if answers "http://127.0.0.1:8000/api/v1/ready"; then
  if answers "http://127.0.0.1:5173/"; then
    echo "The app is already running in another terminal. Web app: $WEB_ORIGIN"
    show_logins
    exit 0
  fi
  echo "The API is running but the web app isn't, so starting the web app here."
  echo "Web app: $WEB_ORIGIN"
  show_logins
  echo
  echo "Keep this terminal open while you test; closing it stops the web app."
  cd "$REPO_ROOT/frontend"
  exec npx vite --host "$WEB_BIND_HOST" --port 5173 --strictPort
fi
exec bash "$REPO_ROOT/scripts/dev-up.sh" --with-demo
