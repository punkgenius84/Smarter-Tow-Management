#!/usr/bin/env bash
# Install the locked backend and frontend dependencies (run once; the dev container runs
# it automatically after it's created).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
python3 -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet --require-hashes -r requirements-dev.lock
.venv/bin/python -m pip install --quiet --no-deps -e .
cd "$ROOT/frontend"
npm ci --no-audit --no-fund
echo "Dependencies installed. Start the app with: bash scripts/dev-up.sh"
