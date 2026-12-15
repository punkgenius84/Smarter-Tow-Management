#!/usr/bin/env bash
# Development only: wipe the local dev database and start it fresh. Use it when the
# database is from an older branch whose migrations were renumbered, so `alembic upgrade
# head` can't find its revision. Everything in it is made-up demo data; the next
# scripts/dev-start.sh recreates the demo company with new logins.
# Refuses anything but the dev container's or your own machine's database.
set -euo pipefail
# shellcheck source=scripts/dev-env.sh
source "$(dirname "$0")/dev-env.sh"
case "$DB_HOST" in
  localhost|127.0.0.1|db) ;;
  *) echo "Refusing: $DB_HOST isn't a local development database." >&2; exit 1 ;;
esac
if [[ "${1:-}" != "--yes" ]]; then
  read -r -p "This deletes everything in the local dev database (demo data only). Type RESET to go on: " answer
  [[ "$answer" == "RESET" ]] || { echo "Nothing changed."; exit 1; }
fi
python - <<'PY'
import os
import psycopg
url = os.environ["STM_DB_ADMIN_URL"].replace("+psycopg", "").rsplit("/", 1)[0] + "/postgres"
with psycopg.connect(url, autocommit=True) as conn:
    conn.execute("DROP DATABASE IF EXISTS smarter_tow WITH (FORCE)")
    conn.execute("CREATE DATABASE smarter_tow OWNER smarter_tow")
PY
rm -f "$REPO_ROOT/backend/.dev-logins.txt"
echo "Dev database is empty. Run: bash scripts/dev-start.sh"
