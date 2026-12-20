#!/usr/bin/env bash
# Development only: show the newest emails the local API "sent". Nothing is really sent in
# development (MAIL_PROVIDER=console); reset and verification emails are written to the
# API's log, and this prints the last few so their links can be opened.
#   bash scripts/dev-mail.sh        # the newest email
#   bash scripts/dev-mail.sh 3      # the newest three
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="$REPO_ROOT/backend/.dev-api.log"
COUNT="${1:-1}"
[[ "$COUNT" =~ ^[0-9]+$ && "$COUNT" -ge 1 ]] || { echo "Usage: bash scripts/dev-mail.sh [how many]" >&2; exit 1; }
if [[ ! -f "$LOG" ]]; then
  echo "No API log yet. Start the app with: bash scripts/dev-start.sh"
  exit 0
fi
python3 - "$LOG" "$COUNT" <<'PY'
import re
import sys

text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
mails = re.findall(r"^--- mail to .*?^---$", text, flags=re.M | re.S)
if not mails:
    print("No emails yet. Use \"Forgot your password?\" or \"Send verification email\" first.")
else:
    print("\n\n".join(mails[-int(sys.argv[2]):]))
PY
