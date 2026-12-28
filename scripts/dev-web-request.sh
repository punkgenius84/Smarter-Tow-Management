#!/usr/bin/env bash
# Development only: send made-up website requests to the local API, the way Big Jay's
# website form will once Smarter Tow is hosted. Nothing leaves the codespace.
#   bash scripts/dev-web-request.sh          # a tow and a quote request
#   bash scripts/dev-web-request.sh new      # one more tow, from a different made-up phone
#   bash scripts/dev-web-request.sh spam     # a request with a link (refused)
# It asks for the website key and hides what you paste, so the key never lands in the
# terminal history or the process list. To paste it once for several runs, first type
#   read -rs STM_WEBSITE_KEY && export STM_WEBSITE_KEY
# paste the key and press Enter. That lasts until the terminal closes.
# The key comes from Company > Website tow-request form > Make website key.
set -euo pipefail
KIND="${1:-normal}"
if [[ $# -gt 1 || "$KIND" == stmwi_* ]]; then
  echo "Leave the key out of the command: it would be saved in the terminal history." >&2
  echo "Run: bash scripts/dev-web-request.sh   and paste the key when it asks." >&2
  exit 1
fi
case "$KIND" in
  normal | new | spam) ;;
  *)
    echo "Usage: bash scripts/dev-web-request.sh [new|spam]" >&2
    exit 1
    ;;
esac
KEY="${STM_WEBSITE_KEY:-}"
if [[ -z "$KEY" ]]; then
  read -rsp "Paste the website key (it stays hidden), then press Enter: " KEY || true
  echo
fi
KEY="${KEY//[[:space:]]/}"
if [[ "$KEY" != stmwi_* ]]; then
  echo "That isn't a website key: it starts with stmwi_. Nothing was sent." >&2
  exit 1
fi
STM_WEBSITE_KEY="$KEY" python3 - "$KIND" <<'PY'
import json
import os
import random
import sys
import urllib.error
import urllib.request

key, kind = os.environ["STM_WEBSITE_KEY"], sys.argv[1]
URL = "http://127.0.0.1:8000/api/v1/public/web-requests"
TOW = {
    "name": "Test Driver", "phone": "(352) 555-0142", "vehicle": "2014 Mazda 6",
    "pickup_address": "I-75 NB near exit 350, Ocala FL",
    "pickup_lat": "29.187233", "pickup_lng": "-82.140091",
    "dropoff_address": "3121 SW 3rd Street, Ocala, FL 34474",
    "service": "Towing", "when_needed": "Right now",
    "problem": "Made-up test: won't start after a stall.", "website": "",
}
QUOTE = {**TOW, "name": "Test Shopper", "phone": "(352) 555-0177", "service": "Auto repair",
         "when_needed": "This week", "problem": "Made-up test: brakes squeak."}
SPAM = {**TOW, "name": "Spam Test", "phone": "(352) 555-0199",
        "problem": "cheap deals at https://spam.example"}
# 555-0100 to 555-0199 are set aside for made-up numbers. The same phone and pickup inside
# 15 minutes counts as one request, so "new" needs a phone the other requests don't use.
last_two = random.choice([n for n in range(100) if n not in (42, 77, 99)])
NEW = {**TOW, "name": "Test Driver Two", "phone": f"(352) 555-01{last_two:02d}"}
sends = {"spam": [("spam", SPAM)], "new": [("new tow", NEW)]}.get(
    kind, [("tow", TOW), ("quote", QUOTE)]
)
for label, body in sends:
    request = urllib.request.Request(
        URL, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "X-Intake-Key": key},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            print(f"{label}: {response.status} {json.loads(response.read())}")
    except urllib.error.HTTPError as error:
        print(f"{label}: {error.code} {error.read().decode(errors='replace')}")
    except urllib.error.URLError as error:
        print(f"{label}: the API isn't answering ({error.reason}). Start it with bash scripts/dev-start.sh")
PY
