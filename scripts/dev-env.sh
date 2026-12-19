# shellcheck shell=bash
# Shared settings for the development scripts (sourced, not run). Development only:
# fixed local passwords for a database that exists only inside the dev container or on
# your own machine. Never use these values anywhere else.

export APP_ENV=development
DB_HOST="${STM_DEV_DB_HOST:-localhost}"
export STM_DB_ADMIN_URL="postgresql+psycopg://smarter_tow:local_dev_only_change_me@${DB_HOST}:5432/smarter_tow"
export STM_MIGRATOR_PASSWORD=local_dev_migrator_only
export STM_APP_PASSWORD=local_dev_app_only
export MIGRATION_DATABASE_URL="postgresql+psycopg://stm_migrator:${STM_MIGRATOR_PASSWORD}@${DB_HOST}:5432/smarter_tow"
export DATABASE_URL="postgresql+psycopg://stm_app:${STM_APP_PASSWORD}@${DB_HOST}:5432/smarter_tow"

if [[ -n "${CODESPACE_NAME:-}" && -n "${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-}" ]]; then
  # Codespaces serves the forwarded port over HTTPS, so the API runs with Secure
  # __Host- cookies and an exact trusted origin, as in production.
  export WEB_ORIGIN="https://${CODESPACE_NAME}-5173.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN}"
  export COOKIE_SECURE=true
  export VITE_ALLOWED_HOSTS="${CODESPACE_NAME}-5173.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN}"
  # Listen on IPv4 inside the codespace so its port forwarder can reach the web app.
  # Plain "localhost" can resolve to IPv6 only, and the forwarded page is then blank.
  # The port is still reachable only through Codespaces' signed-in forwarding, and
  # Vite's allowed-hosts check still applies.
  export WEB_BIND_HOST=0.0.0.0
else
  # Plain http://localhost: Secure cookies can't be used (backend/README.md).
  export WEB_ORIGIN="http://localhost:5173"
  export COOKIE_SECURE=false
  unset VITE_ALLOWED_HOSTS
  export WEB_BIND_HOST=127.0.0.1
fi
export TRUSTED_ORIGINS="$WEB_ORIGIN"
if [[ -n "${CODESPACE_NAME:-}" && -n "${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-}" ]]; then
  # Codespaces' port forwarder rewrites the browser's Origin header to a localhost origin
  # before the request reaches the app, so the API also has to trust those here. Inside a
  # codespace this check can't tell sites apart anyway; the CSRF tokens still protect
  # every write. Development only: staging and production trust exact https origins.
  export TRUSTED_ORIGINS="$WEB_ORIGIN,https://localhost:5173,http://localhost:5173"
fi

# Route miles: with a free openrouteservice.org key saved as the Codespaces secret
# ROUTING_API_KEY, real routes are used; otherwise made-up demo routes, so the screens
# can be tried. Set ROUTING_PROVIDER yourself to override (off, ors, google, demo).
if [[ -z "${ROUTING_PROVIDER:-}" ]]; then
  if [[ -n "${ROUTING_API_KEY:-}" ]]; then export ROUTING_PROVIDER=ors; else export ROUTING_PROVIDER=demo; fi
fi

# Map pins: the free U.S. Census geocoder (no key). It sends the call's address to
# geocoding.geo.census.gov. Set GEOCODER=demo to test offline, or off to turn it off.
export GEOCODER="${GEOCODER:-census}"

# Development mail: nothing is sent. Reset and verification emails print in the terminal
# that runs the API, so the links can be opened while testing. Never set these outside a
# developer's own machine or codespace (config_check refuses console mail in staging and
# production).
export MAIL_PROVIDER="${MAIL_PROVIDER:-console}"
export MAIL_DEV_SHOW_LINKS="${MAIL_DEV_SHOW_LINKS:-1}"
export APP_BASE_URL="${APP_BASE_URL:-$WEB_ORIGIN}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export REPO_ROOT
if [[ -x "$REPO_ROOT/backend/.venv/bin/python" ]]; then
  export PATH="$REPO_ROOT/backend/.venv/bin:$PATH"
fi
