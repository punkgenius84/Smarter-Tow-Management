#!/usr/bin/env bash
# Start the whole app for development and testing: prepare the database (roles,
# migrations, grants), start the API, then the web app. Ctrl+C stops both.
# Synthetic data only. See docs/DEV_TESTING.md.
set -euo pipefail
# shellcheck source=scripts/dev-env.sh
source "$(dirname "$0")/dev-env.sh"
cd "$REPO_ROOT/backend"

echo "Waiting for PostgreSQL..."
for _ in $(seq 1 60); do
  if python -c "import os, psycopg; psycopg.connect(os.environ['STM_DB_ADMIN_URL'].replace('+psycopg', '')).close()" 2>/dev/null; then
    break
  fi
  sleep 1
done

python -m app.db_roles bootstrap
DATABASE_URL="$MIGRATION_DATABASE_URL" alembic upgrade head
python -m app.db_roles grant
python -m app.db_roles check

API_LOG="$REPO_ROOT/backend/.dev-api.log"
uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers --no-server-header \
  >"$API_LOG" 2>&1 &
API_PID=$!
trap 'kill "$API_PID" 2>/dev/null || true' EXIT INT TERM

for _ in $(seq 1 30); do
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready', timeout=2)" 2>/dev/null; then
    break
  fi
  if ! kill -0 "$API_PID" 2>/dev/null; then
    echo "The API stopped during startup; its log follows:" >&2
    tail -n 40 "$API_LOG" >&2
    exit 1
  fi
  sleep 1
done

echo
echo "API ready (log: backend/.dev-api.log)."
echo "Web app: $WEB_ORIGIN"
echo "First time? In another terminal run: bash scripts/dev-new-company.sh"
echo "Then, to test each role: bash scripts/dev-demo-team.sh"
echo
cd "$REPO_ROOT/frontend"
npx vite --port 5173 --strictPort
