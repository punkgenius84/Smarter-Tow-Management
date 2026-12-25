#!/usr/bin/env bash
# Development only: send made-up website requests to the local API, the way Big Jay's
# website form will once Smarter Tow is hosted. Nothing leaves the codespace.
#   bash scripts/dev-web-request.sh stmwi_...          # a tow and a quote request
#   bash scripts/dev-web-request.sh stmwi_... spam     # a request with a link (refused)
# The key comes from Company > Website tow-request form > Make website key.
set -euo pipefail
KEY="${1:-}"
KIND="${2:-normal}"
if [[ "$KEY" != stmwi_* ]]; then
  echo "Usage: bash scripts/dev-web-request.sh <website key starting with stmwi_> [spam]" >&2
  exit 1
fi
python3 - "$KEY" "$KIND" <<'PY'
import json
import sys
import urllib.error
import urllib.request

key, kind = sys.argv[1], sys.argv[2]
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
sends = [("spam", SPAM)] if kind == "spam" else [("tow", TOW), ("quote", QUOTE)]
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
